"""Smoke tests for distribution-level metadata."""

from __future__ import annotations

from pathlib import Path

import caesar


def test_package_ships_py_typed_marker() -> None:
    """PEP 561: downstream type-checkers (incl. ADR-0035 plugins)
    rely on ``caesar/py.typed`` being present to use CAESAR's
    inline type hints. Removing it silently downgrades every
    consumer to ``ignore_missing_imports``.
    """

    package_root = Path(caesar.__file__).parent
    marker = package_root / "py.typed"
    assert marker.is_file(), (
        f"caesar/py.typed not found at {marker} — downstream consumers will "
        "lose strict mypy support on caesar.* imports (PEP 561)."
    )
