"""Shared NiceGUI test isolation fixtures for tests/frontend/."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from nicegui import core


@pytest.fixture(autouse=True)
def _isolate_nicegui_core_loop() -> Iterator[None]:
    """Reset nicegui.core when a previous async user_simulation test left a closed loop."""
    if core.loop is not None and (core.loop.is_closed() or not core.loop.is_running()):
        core.reset()
    yield
    if core.loop is not None and (core.loop.is_closed() or not core.loop.is_running()):
        core.reset()
