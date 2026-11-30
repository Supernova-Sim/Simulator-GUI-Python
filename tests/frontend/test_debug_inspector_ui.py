"""Headless NiceGUI UI tests for Run & Debug inspector drawer and Time Scrubber."""

from __future__ import annotations

import ast
import asyncio
from datetime import UTC, datetime
from pathlib import Path

from nicegui import core, ui
from nicegui.client import Client
from nicegui.page import page

from frontend.components.air_brakes_panel import apply_air_brakes_hardware_change
from frontend.components.debug_inspector import (
    render_debug_inspector_panel,
    resolve_active_calculation_trace,
)
from frontend.components.plotly_charts import (
    build_run_comparison_figure,
    build_run_comparison_rows,
    render_run_comparison_panel,
)
from frontend.components.rocket_blueprint import build_rocket_blueprint_svg
from frontend.state import AppState
from hefesto.domain import (
    AirBrakeHardwareSpec,
    FlightResult,
    SimulationResult,
)
from hefesto.services import (
    build_static_calculation_trace,
    build_working_rocket_blueprint,
    load_rocket_spec,
)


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


def test_comparator_backward_compatibility_new_air_brake_vs_legacy_run() -> None:
    rocket = load_rocket_spec("hefesto_v1")
    new_trace = build_static_calculation_trace(rocket).model_copy(update={"mode": "simulation"})

    run_new = SimulationResult(
        run_id="run_new_ab",
        created_at_utc=datetime.now(UTC),
        mission_name="new_ab",
        motor_name=rocket.motor.name,
        flight=FlightResult(
            apogee_agl_m=2980.0,
            apogee_msl_m=4381.0,
            apogee_time_s=24.2,
            flight_time_s=95.0,
            max_speed_ms=290.0,
            max_mach=0.86,
            rail_exit_velocity_ms=26.5,
            min_static_margin_calibers=2.2,
            total_impulse_ns=11000.0,
            dry_mass_kg=18.5,
            altitude_agl_series=((0.0, 0.0), (24.2, 2980.0)),
            vertical_velocity_series=((0.0, 0.0), (24.2, 0.0)),
            air_brake_time_s=(5.0, 12.0),
            air_brake_commanded_deployment=(0.8, 0.2),
            air_brake_actual_deployment=(0.7, 0.2),
            air_brake_cd=(0.9, 0.25),
            air_brake_max_normal_force_n=385.0,
        ),
        calculation_trace=new_trace,
    )
    run_legacy = SimulationResult(
        run_id="run_legacy_no_ab",
        created_at_utc=datetime.now(UTC),
        mission_name="legacy_no_ab",
        motor_name=rocket.motor.name,
        flight=FlightResult(
            apogee_agl_m=0.0,  # zero edge case (must not trigger ZeroDivisionError)
            apogee_msl_m=1401.0,
            apogee_time_s=0.0,
            flight_time_s=0.0,
            max_speed_ms=0.0,
            max_mach=0.0,
            rail_exit_velocity_ms=0.0,
            min_static_margin_calibers=1.5,
            total_impulse_ns=11000.0,
            dry_mass_kg=18.5,
            air_brake_time_s=(),
            air_brake_max_normal_force_n=None,
        ),
        calculation_trace=None,
    )

    rows = build_run_comparison_rows(run_new, run_legacy)
    assert len(rows) == 4
    force_row = rows[3]
    assert force_row.value_a == 385.0
    assert force_row.value_b is None
    assert force_row.delta == -385.0

    fig = build_run_comparison_figure(run_new, run_legacy)
    assert len(fig.data) == 2  # run_new has altitude + vz; run_legacy has empty series

    with Client(page("/test-legacy-comparator")) as client:
        with client.content:
            render_run_comparison_panel(run_new, run_legacy)


def test_chained_mutation_air_brake_updates_signature_blueprint_and_trace() -> None:
    state = AppState()
    state.initialize(compose_default=False)
    rocket0 = state.ensure_working_rocket()
    sig0 = state.run_state.simulation_signature(state.catalog_state, state.editor_state)
    svg0 = build_rocket_blueprint_svg(
        build_working_rocket_blueprint(rocket0, motor=rocket0.motor)
    )
    trace0 = build_static_calculation_trace(rocket0, motor=rocket0.motor)
    modes0 = next(
        st.substituted
        for stage in trace0.stages
        for st in stage.steps
        if st.step_id == "inputs.modes"
    )
    assert "air_brake=ausente" in modes0

    # Mutate Air Brake hardware via panel helper.
    hw = AirBrakeHardwareSpec(name="ChainAB", reference_area_m2=0.015)
    apply_air_brakes_hardware_change(state, hw)

    rocket1 = state.ensure_working_rocket()
    sig1 = state.run_state.simulation_signature(state.catalog_state, state.editor_state)
    svg1 = build_rocket_blueprint_svg(
        build_working_rocket_blueprint(rocket1, motor=rocket1.motor)
    )
    trace1 = build_static_calculation_trace(rocket1, motor=rocket1.motor)
    modes1 = next(
        st.substituted
        for stage in trace1.stages
        for st in stage.steps
        if st.step_id == "inputs.modes"
    )

    assert sig1 != sig0
    assert svg1 != svg0
    assert 'data-component-id="air_brake"' in svg1
    assert "air_brake=instalado" in modes1


def test_time_scrubber_slider_uses_throttled_change_event() -> None:
    async def scenario() -> None:
        prev_loop = core.loop
        core.loop = asyncio.get_running_loop()
        try:
            state = AppState()
            state.initialize()
            rocket = load_rocket_spec("hefesto_v1")
            state.editor_state.working_rocket_spec = rocket
            sim_trace = build_static_calculation_trace(rocket).model_copy(
                update={"mode": "simulation"}
            )
            state.run_state.last_result = SimulationResult(
                run_id="run_slider_audit",
                created_at_utc=datetime.now(UTC),
                mission_name="slider_audit",
                motor_name=rocket.motor.name,
                flight=FlightResult(
                    apogee_agl_m=1500.0,
                    apogee_msl_m=1800.0,
                    apogee_time_s=18.0,
                    flight_time_s=40.0,
                    max_speed_ms=220.0,
                    max_mach=0.65,
                    rail_exit_velocity_ms=25.0,
                    min_static_margin_calibers=2.0,
                    total_impulse_ns=8000.0,
                    dry_mass_kg=15.0,
                    altitude_agl_series=((0.0, 0.0), (18.0, 1500.0), (40.0, 0.0)),
                    vertical_velocity_series=((0.0, 0.0), (18.0, 0.0), (40.0, -8.0)),
                ),
                calculation_trace=sim_trace,
            )

            with Client(page("/test-scrubber-slider-audit")) as client:
                with client.content:
                    host = render_debug_inspector_panel(state)

                sliders = [el for el in host.descendants() if isinstance(el, ui.slider)]
                assert len(sliders) == 1
                slider = sliders[0]

                # Must NOT bind continuous on_change (value change handlers must be empty).
                assert not slider._change_handlers
                # Must bind throttled 'change' commit listener.
                change_listeners = [
                    listener
                    for listener in slider._event_listeners.values()
                    if listener.type == "change"
                ]
                assert len(change_listeners) == 1
                assert change_listeners[0].throttle >= 0.1

                # Dispatching 'change' via NiceGUI updates scrubber_time_s cleanly.
                client.handle_event(
                    {
                        "id": slider.id,
                        "listener_id": change_listeners[0].id,
                        "args": ["12.5"],
                    }
                )
                await asyncio.sleep(0)
                assert state.run_state.scrubber_time_s == 12.5
        finally:
            core.loop = prev_loop

    asyncio.run(scenario())
