"""Plugin runtime context (ADR-0035).

The loader passes one :class:`PluginContext` per plugin into the
plugin's factory. Plugins read what they need and ignore the rest;
fields are kept narrow and stable because they are part of the
plugin contract.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from pydantic import BaseModel

if TYPE_CHECKING:
    from caesar.bus.client import Bus
    from caesar.config import CaesarSettings
    from caesar.db.audit import AuditLogger
    from caesar.llm.gateway import LLMGateway


@dataclass(frozen=True)
class PluginContext:
    """Runtime collaborators handed to a plugin factory.

    ``plugin_settings`` is the populated, validated instance of the
    plugin's declared ``settings_model``, or ``None`` when the plugin
    didn't declare one. ``worker_id`` is the entry-point name + the
    plugin's declared worker_id (they must match), provided so the
    plugin can audit-log under a well-known id without reaching back
    into its own manifest.
    """

    bus: Bus
    audit: AuditLogger
    gateway: LLMGateway
    settings: CaesarSettings
    plugin_settings: BaseModel | None
    worker_id: str
