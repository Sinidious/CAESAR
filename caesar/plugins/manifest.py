"""Plugin manifest + ``@plugin`` decorator (ADR-0035).

A plugin's factory function is decorated with :func:`plugin` to attach
a :class:`PluginManifest`. The loader reads the manifest before
invoking the factory, so collisions and version mismatches are
detected without instantiating the worker.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from pydantic import BaseModel

if TYPE_CHECKING:
    from caesar.legion.worker import Worker
    from caesar.plugins.context import PluginContext


PluginFactory = Callable[["PluginContext"], "Worker"]
"""A callable that receives a populated :class:`PluginContext` and
returns a ready-to-start :class:`Worker`."""


MANIFEST_ATTR = "__caesar_plugin_manifest__"
"""Attribute set by :func:`plugin` on the decorated factory."""


@dataclass(frozen=True)
class PluginManifest:
    """Static metadata describing a Legion plugin.

    ``requires_caesar`` is a PEP 440 specifier (e.g. ``">=2.0,<3.0"``).
    The loader refuses to load a plugin whose constraint does not
    accept the running CAESAR version. ``capabilities`` is a tuple to
    keep the manifest hashable + immutable.
    """

    worker_id: str
    capabilities: tuple[str, ...]
    version: str
    requires_caesar: str
    settings_model: type[BaseModel] | None = None


def plugin(
    *,
    worker_id: str,
    capabilities: list[str] | tuple[str, ...],
    version: str,
    requires_caesar: str,
    settings_model: type[BaseModel] | None = None,
) -> Callable[[PluginFactory], PluginFactory]:
    """Mark a function as a CAESAR plugin factory.

    Attaches a :class:`PluginManifest` to the function as the
    :data:`MANIFEST_ATTR` attribute so the loader can read static
    metadata without invoking the factory.
    """

    if not worker_id:
        raise ValueError("plugin: worker_id must be a non-empty string")
    if not capabilities:
        raise ValueError("plugin: capabilities must contain at least one entry")
    if not version:
        raise ValueError("plugin: version must be a non-empty string")
    if not requires_caesar:
        raise ValueError("plugin: requires_caesar must be a non-empty PEP 440 specifier")

    manifest = PluginManifest(
        worker_id=worker_id,
        capabilities=tuple(capabilities),
        version=version,
        requires_caesar=requires_caesar,
        settings_model=settings_model,
    )

    def decorate(fn: PluginFactory) -> PluginFactory:
        setattr(fn, MANIFEST_ATTR, manifest)
        return fn

    return decorate


def get_manifest(target: object) -> PluginManifest | None:
    """Return the manifest attached to a factory, or ``None`` if absent."""

    candidate = getattr(target, MANIFEST_ATTR, None)
    if isinstance(candidate, PluginManifest):
        return candidate
    return None
