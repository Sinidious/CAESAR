"""Out-of-tree Legion plugin loader (ADR-0035).

The :func:`plugin` decorator and :class:`PluginContext` form the public
contract for third-party CAESAR plugins. The :mod:`caesar.plugins.loader`
module is the internal machinery Praetor uses to discover, validate, and
instantiate plugins at lifespan start.

A plugin package declares an entry point in the ``caesar.plugins``
group:

.. code-block:: toml

    [project.entry-points."caesar.plugins"]
    mqtt_publisher = "caesar_plugin_mqtt:build_worker"

The referenced callable is a :data:`PluginFactory` decorated with
:func:`plugin` to attach a :class:`PluginManifest`:

.. code-block:: python

    from caesar.plugins import PluginContext, plugin
    from caesar.legion.worker import Worker

    @plugin(
        worker_id="mqtt_publisher",
        capabilities=["mqtt.publish"],
        version="0.1.0",
        requires_caesar=">=2.0,<3.0",
        settings_model=MqttSettings,
    )
    def build_worker(ctx: PluginContext) -> Worker:
        return MqttPublisherWorker(
            bus=ctx.bus,
            settings=ctx.plugin_settings,
            audit=ctx.audit,
        )
"""

from __future__ import annotations

from caesar.plugins.context import PluginContext
from caesar.plugins.manifest import (
    PluginFactory,
    PluginManifest,
    get_manifest,
    plugin,
)

__all__ = [
    "PluginContext",
    "PluginFactory",
    "PluginManifest",
    "get_manifest",
    "plugin",
]
