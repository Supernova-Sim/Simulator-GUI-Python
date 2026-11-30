"""Headless NiceGUI UI tests for Run & Debug inspector drawer and Time Scrubber."""

from __future__ import annotations

import ast
import asyncio
from datetime import UTC, datetime
from pathlib import Path

from nicegui import core, ui
from nicegui.client import Client
from nicegui.page import page

from frontend.components.debug_inspector import (
    render_debug_inspector_panel,
    resolve_active_calculation_trace,
)
from frontend.state import AppState
from hefesto.domain import (
    AirBrakeHardwareSpec,
    FlightResult,
    SimulationResult,
)
from hefesto.services import build_static_calculation_trace, load_rocket_spec


def _collect_element_texts(root: ui.element) -> list[str]:
    texts: list[str] = []
    for elem in root.descendants():
        text = getattr(elem, "text", None)
        if isinstance(text, str) and text:
            texts.append(text)
    return texts


def _collect_html_contents(root: ui.element) -> list[str]:
    return [elem.content for elem in root.descendants() if isinstance(elem, ui.html)]


def test_debug_inspector_renders_empty_preview_and_simulation_modes() -> None:
    async def scenario() -> None:
        prev_loop = core.loop
        core.loop = asyncio.get_running_loop()
        try:
            state = AppState()
            state.initialize()
            # 1. Empty state (working_rocket_spec is None, last_result is None)
            assert resolve_active_calculation_trace(state) is None
            with Client(page("/test-debug-inspector-ui")) as client:
                with client.content:
                    host = render_debug_inspector_panel(state)
                empty_texts = " | ".join(_collect_element_texts(host))
                assert "VAZIO" in empty_texts

                # 2. Preview mode (working_rocket_spec loaded)
                rocket = load_rocket_spec("hefesto_v1").model_copy(
                    update={
                        "air_brakes": AirBrakeHardwareSpec(
                            name="DebugAB", reference_area_m2=0.012
                        )
                    }
                )
                state.editor_state.working_rocket_spec = rocket
                state.notify()
                await asyncio.sleep(0)
                preview_trace = resolve_active_calculation_trace(state)
                assert preview_trace is not None and preview_trace.mode == "preview"
                preview_texts = " | ".join(_collect_element_texts(host))
                assert "PREVIEW ESTÁTICO" in preview_texts
                assert "Call Stack (Pipeline)" in preview_texts

                # 3. Watch pin toggle & blueprint component selection from step
                initial_pins = state.run_state.pinned_watch_ids
                state.run_state.toggle_watch_pin("structure.i_transverse")
                assert "structure.i_transverse" in state.run_state.pinned_watch_ids
                state.run_state.toggle_watch_pin("structure.i_transverse")
                assert state.run_state.pinned_watch_ids == initial_pins

                state.editor_state.select_blueprint_component("component:0")
                assert state.editor_state.selected_component_id == "component:0"

                # 4. Simulation mode with Time Scrubber + mini-blueprint SVG
                sim_trace = build_static_calculation_trace(rocket).model_copy(
                    update={"mode": "simulation"}
                )
                flight = FlightResult(
                    apogee_agl_m=1500.0,
                    apogee_msl_m=1800.0,
                    apogee_time_s=18.0,
                    flight_time_s=65.0,
                    max_speed_ms=240.0,
                    max_mach=0.72,
                    rail_exit_velocity_ms=26.0,
                    min_static_margin_calibers=2.1,
                    total_impulse_ns=8000.0,
                    dry_mass_kg=15.0,
                    altitude_agl_series=((0.0, 0.0), (18.0, 1500.0), (65.0, 0.0)),
                    vertical_velocity_series=((0.0, 0.0), (18.0, 0.0), (65.0, -8.0)),
                    speed_series=((0.0, 0.0), (18.0, 12.0), (65.0, 8.0)),
                    mach_series=((0.0, 0.0), (18.0, 0.04), (65.0, 0.02)),
                    air_brake_time_s=(0.0, 10.0, 18.0, 65.0),
                    air_brake_commanded_deployment=(0.0, 0.8, 0.0, 0.0),
                    air_brake_actual_deployment=(0.0, 0.75, 0.0, 0.0),
                    air_brake_cd=(0.0, 0.9, 0.0, 0.0),
                )
                state.run_state.last_result = SimulationResult(
                    run_id="run_debug_ui_test",
                    created_at_utc=datetime.now(UTC),
                    mission_name="debug_test",
                    motor_name=rocket.motor.name,
                    flight=flight,
                    calculation_trace=sim_trace,
                )
                state.run_state.set_scrubber_time(10.0)
                await asyncio.sleep(0)

                sim_texts = " | ".join(_collect_element_texts(host))
                assert "SIMULAÇÃO 6-DOF" in sim_texts
                assert "Time Scrubber Pós-Voo" in sim_texts
                assert "Burnout" in sim_texts
                assert "Apogeu" in sim_texts
                assert "Impacto" in sim_texts
                svgs = _collect_html_contents(host)
                assert svgs and "<svg " in svgs[0]
                assert 'data-component-id="air_brake"' in svgs[0]
        finally:
            core.loop = prev_loop

    asyncio.run(scenario())


def test_app_state_facade_has_no_debug_or_trace_members() -> None:
    facade_path = Path(__file__).resolve().parents[2] / "frontend" / "state" / "__init__.py"
    tree = ast.parse(facade_path.read_text(encoding="utf-8"))
    app_state_cls = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "AppState"
    )
    member_names = {
        node.name
        for node in app_state_cls.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    forbidden = {
        name
        for name in member_names
        if any(tok in name for tok in ("debug", "trace", "scrubber", "watch_pin"))
    }
    assert forbidden == set()
