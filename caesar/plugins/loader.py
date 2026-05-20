"""Plugin discovery + validation (ADR-0035).

Praetor calls :func:`load_plugins` once during lifespan startup, after
in-process workers are built. The loader walks
``importlib.metadata.entry_points(group="caesar.plugins")``, validates
each entry's manifest, populates per-plugin settings from
``CAESAR_PLUGINS__<WORKER_ID>__*`` env vars, invokes each factory, and
returns the list of ready-to-start :class:`Worker` instances.

Rejections never abort startup — each is logged + audited as
``plugin.load.rejected`` and the loader moves on. A clean acceptance
emits ``plugin.load.succeeded``.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from importlib.metadata import EntryPoint, entry_points
from typing import TYPE_CHECKING, Any, TypeVar

from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version
from pydantic import BaseModel, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict

from caesar import __version__ as CAESAR_VERSION
from caesar.log import get_logger
from caesar.plugins.context import PluginContext
from caesar.plugins.manifest import MANIFEST_ATTR, PluginManifest, get_manifest

if TYPE_CHECKING:
    from caesar.bus.client import Bus
    from caesar.config import CaesarSettings
    from caesar.db.audit import AuditLogger
    from caesar.legion.worker import Worker
    from caesar.llm.gateway import LLMGateway


ENTRY_POINT_GROUP = "caesar.plugins"

# Rejection reason codes (also used as the ``reason`` payload field on
# ``plugin.load.rejected`` audit rows — keep stable, operators grep them).
REJECT_IMPORT_ERROR = "import_error"
REJECT_MISSING_MANIFEST = "missing_manifest"
REJECT_NAME_MISMATCH = "entry_point_name_mismatch"
REJECT_INVALID_REQUIRES = "invalid_requires_caesar"
REJECT_VERSION_MISMATCH = "version_mismatch"
REJECT_WORKER_ID_COLLISION = "worker_id_collision"
REJECT_CAPABILITY_COLLISION = "capability_collision"
REJECT_SETTINGS_ERROR = "settings_error"
REJECT_FACTORY_ERROR = "factory_error"
REJECT_IDENTITY_MISMATCH = "identity_mismatch"
REJECT_NOT_IN_ALLOWLIST = "not_in_allowlist"


_logger = get_logger("caesar.plugins.loader")


@dataclass(frozen=True)
class LoadOutcome:
    """Result of processing one discovered entry point.

    ``worker`` is populated on success; ``reason`` is populated on
    rejection. Returned by :func:`_load_one_entry` and surfaced from
    :func:`load_plugins_with_outcomes` for test introspection.
    """

    entry_point_name: str
    distribution: str | None
    manifest: PluginManifest | None
    worker: Worker | None
    reason: str | None
    detail: str | None


async def load_plugins(
    *,
    bus: Bus,
    audit: AuditLogger,
    gateway: LLMGateway,
    settings: CaesarSettings,
    existing_worker_ids: Iterable[str] = (),
    existing_capabilities: Iterable[str] = (),
    entry_points_iter: Iterable[EntryPoint] | None = None,
) -> list[Worker]:
    """Discover and instantiate every accepted plugin.

    Returns the list of constructed :class:`Worker` instances. The
    caller is responsible for ``await worker.start()`` (matching the
    in-process worker pattern in ``praetor/app.py``).
    """

    outcomes = await load_plugins_with_outcomes(
        bus=bus,
        audit=audit,
        gateway=gateway,
        settings=settings,
        existing_worker_ids=existing_worker_ids,
        existing_capabilities=existing_capabilities,
        entry_points_iter=entry_points_iter,
    )
    return [o.worker for o in outcomes if o.worker is not None]


async def load_plugins_with_outcomes(
    *,
    bus: Bus,
    audit: AuditLogger,
    gateway: LLMGateway,
    settings: CaesarSettings,
    existing_worker_ids: Iterable[str] = (),
    existing_capabilities: Iterable[str] = (),
    entry_points_iter: Iterable[EntryPoint] | None = None,
) -> list[LoadOutcome]:
    """Like :func:`load_plugins` but returns the full per-entry outcome.

    Lifespan code wants the worker list; tests want to inspect
    rejection reasons. The two functions share all the logic — this
    one is the lower-level surface.
    """

    if not settings.plugins.enabled:
        _logger.info("plugins.disabled")
        return []

    if entry_points_iter is None:
        entries: list[EntryPoint] = list(entry_points(group=ENTRY_POINT_GROUP))
    else:
        entries = list(entry_points_iter)

    seen_worker_ids: set[str] = set(existing_worker_ids)
    seen_capabilities: set[str] = set(existing_capabilities)
    allowlist = settings.plugins.allowlist

    outcomes: list[LoadOutcome] = []
    for entry in entries:
        outcome = await _load_one_entry(
            entry,
            bus=bus,
            audit=audit,
            gateway=gateway,
            settings=settings,
            allowlist=allowlist,
            seen_worker_ids=seen_worker_ids,
            seen_capabilities=seen_capabilities,
        )
        outcomes.append(outcome)
        if outcome.worker is not None and outcome.manifest is not None:
            seen_worker_ids.add(outcome.manifest.worker_id)
            seen_capabilities.update(outcome.manifest.capabilities)
    return outcomes


async def _load_one_entry(
    entry: EntryPoint,
    *,
    bus: Bus,
    audit: AuditLogger,
    gateway: LLMGateway,
    settings: CaesarSettings,
    allowlist: list[str] | None,
    seen_worker_ids: set[str],
    seen_capabilities: set[str],
) -> LoadOutcome:
    """Validate + instantiate one plugin. Audit + log every outcome."""

    name = entry.name
    dist_name = _distribution_name(entry)

    if allowlist is not None and (dist_name is None or dist_name not in allowlist):
        return await _reject(
            audit,
            entry,
            dist_name,
            None,
            REJECT_NOT_IN_ALLOWLIST,
            detail=(f"distribution {dist_name!r} not in CAESAR_PLUGINS__ALLOWLIST"),
        )

    try:
        target = entry.load()
    except Exception as exc:
        return await _reject(
            audit,
            entry,
            dist_name,
            None,
            REJECT_IMPORT_ERROR,
            detail=f"{type(exc).__name__}: {exc}",
        )

    manifest = get_manifest(target)
    if manifest is None:
        return await _reject(
            audit,
            entry,
            dist_name,
            None,
            REJECT_MISSING_MANIFEST,
            detail=(
                f"factory {target!r} has no {MANIFEST_ATTR} attribute; "
                "decorate with caesar.plugins.plugin(...)"
            ),
        )

    if manifest.worker_id != name:
        return await _reject(
            audit,
            entry,
            dist_name,
            manifest,
            REJECT_NAME_MISMATCH,
            detail=(
                f"entry point name {name!r} does not match manifest "
                f"worker_id {manifest.worker_id!r}"
            ),
        )

    try:
        spec = SpecifierSet(manifest.requires_caesar)
    except InvalidSpecifier as exc:
        return await _reject(
            audit,
            entry,
            dist_name,
            manifest,
            REJECT_INVALID_REQUIRES,
            detail=f"invalid requires_caesar={manifest.requires_caesar!r}: {exc}",
        )

    try:
        current = Version(CAESAR_VERSION)
    except InvalidVersion:  # pragma: no cover - CAESAR's version is always valid
        current = Version("0.0.0")

    # ``in`` ignores prereleases by default; allow them so plugins built
    # against ``>=2.0`` load on a ``2.0.0a1`` CAESAR.
    if not spec.contains(current, prereleases=True):
        return await _reject(
            audit,
            entry,
            dist_name,
            manifest,
            REJECT_VERSION_MISMATCH,
            detail=(
                f"CAESAR {CAESAR_VERSION} does not satisfy "
                f"requires_caesar={manifest.requires_caesar!r}"
            ),
        )

    if manifest.worker_id in seen_worker_ids:
        return await _reject(
            audit,
            entry,
            dist_name,
            manifest,
            REJECT_WORKER_ID_COLLISION,
            detail=f"worker_id {manifest.worker_id!r} already in use",
        )

    collisions = sorted(c for c in manifest.capabilities if c in seen_capabilities)
    if collisions:
        return await _reject(
            audit,
            entry,
            dist_name,
            manifest,
            REJECT_CAPABILITY_COLLISION,
            detail=f"capabilities already claimed: {collisions}",
        )

    plugin_settings: BaseModel | None = None
    if manifest.settings_model is not None:
        try:
            plugin_settings = build_plugin_settings(
                manifest.settings_model, worker_id=manifest.worker_id
            )
        except ValidationError as exc:
            return await _reject(
                audit,
                entry,
                dist_name,
                manifest,
                REJECT_SETTINGS_ERROR,
                detail=f"plugin settings validation failed: {exc.errors()}",
            )

    ctx = PluginContext(
        bus=bus,
        audit=audit,
        gateway=gateway,
        settings=settings,
        plugin_settings=plugin_settings,
        worker_id=manifest.worker_id,
    )

    try:
        worker = target(ctx)
    except Exception as exc:
        return await _reject(
            audit,
            entry,
            dist_name,
            manifest,
            REJECT_FACTORY_ERROR,
            detail=f"factory raised: {type(exc).__name__}: {exc}",
        )

    if worker.worker_id != manifest.worker_id:
        return await _reject(
            audit,
            entry,
            dist_name,
            manifest,
            REJECT_IDENTITY_MISMATCH,
            detail=(
                f"worker.worker_id={worker.worker_id!r} != "
                f"manifest.worker_id={manifest.worker_id!r}"
            ),
        )

    worker_capabilities = tuple(worker.capabilities)
    if worker_capabilities != manifest.capabilities:
        return await _reject(
            audit,
            entry,
            dist_name,
            manifest,
            REJECT_IDENTITY_MISMATCH,
            detail=(
                f"worker.capabilities={list(worker_capabilities)} != "
                f"manifest.capabilities={list(manifest.capabilities)}"
            ),
        )

    await audit.record(
        "plugin.load.succeeded",
        {
            "entry_point": name,
            "distribution": dist_name,
            "worker_id": manifest.worker_id,
            "capabilities": list(manifest.capabilities),
            "version": manifest.version,
            "requires_caesar": manifest.requires_caesar,
        },
    )
    _logger.info(
        "plugins.load.succeeded",
        entry_point=name,
        distribution=dist_name,
        worker_id=manifest.worker_id,
        version=manifest.version,
    )
    return LoadOutcome(
        entry_point_name=name,
        distribution=dist_name,
        manifest=manifest,
        worker=worker,
        reason=None,
        detail=None,
    )


async def _reject(
    audit: AuditLogger,
    entry: EntryPoint,
    distribution: str | None,
    manifest: PluginManifest | None,
    reason: str,
    *,
    detail: str | None,
) -> LoadOutcome:
    """Audit + log a rejection and return the matching outcome."""

    payload: dict[str, Any] = {
        "entry_point": entry.name,
        "distribution": distribution,
        "reason": reason,
    }
    if detail is not None:
        payload["detail"] = detail
    if manifest is not None:
        payload["worker_id"] = manifest.worker_id
        payload["version"] = manifest.version
    await audit.record("plugin.load.rejected", payload)
    _logger.warning(
        "plugins.load.rejected",
        entry_point=entry.name,
        distribution=distribution,
        reason=reason,
        detail=detail,
    )
    return LoadOutcome(
        entry_point_name=entry.name,
        distribution=distribution,
        manifest=manifest,
        worker=None,
        reason=reason,
        detail=detail,
    )


def _distribution_name(entry: EntryPoint) -> str | None:
    """Best-effort: return the PyPI distribution name behind an entry point.

    ``entry.dist`` is available on Python 3.10+. Some synthetic
    entry points constructed by tests have ``None`` for ``dist``;
    return ``None`` so allow-list logic can treat them uniformly.
    """

    dist = entry.dist
    if dist is None:
        return None
    # ``PackageMetadata`` is typed as a stub Protocol that doesn't declare
    # ``.get``, but the concrete return is an ``email.message.Message``
    # which does. Access through ``Any`` to avoid the false-positive.
    metadata: Any = dist.metadata
    name = metadata.get("Name")
    return name if isinstance(name, str) and name else None


_PluginSettingsT = TypeVar("_PluginSettingsT", bound=BaseModel)


def build_plugin_settings(
    model_cls: type[_PluginSettingsT],
    *,
    worker_id: str,
) -> _PluginSettingsT:
    """Instantiate ``model_cls`` from ``CAESAR_PLUGINS__<WORKER_ID>__*`` env.

    Builds a one-shot :class:`BaseSettings` subclass that mixes in the
    plugin's model so pydantic-settings reads env vars under the plugin's
    prefix into the plugin's own fields. The plugin author writes a plain
    :class:`BaseModel`; the loader applies the env source.

    Exposed at module scope so plugin authors can call it from tests
    against their own settings model.
    """

    config = SettingsConfigDict(
        env_prefix=f"CAESAR_PLUGINS__{worker_id.upper()}__",
        env_nested_delimiter="__",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    adapter = type(
        f"_{model_cls.__name__}_PluginSettings",
        (BaseSettings, model_cls),
        {"model_config": config},
    )
    instance = adapter()
    assert isinstance(instance, model_cls)
    return instance
