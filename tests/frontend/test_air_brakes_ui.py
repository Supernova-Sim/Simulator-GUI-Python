"""Frontend tests for Air Brakes panel, Plotly telemetry, 2-run comparison, and AppState hygiene."""

from __future__ import annotations

import ast
import asyncio
from datetime import UTC, datetime
from pathlib import Path

import pytest
from nicegui import Client, core, ui
from nicegui.page import page

from frontend.components import (
    apply_air_brakes_control_change,
    apply_air_brakes_hardware_change,
    build_air_brakes_figure,
    build_run_comparison_figure,
    build_run_comparison_rows,
    default_strategy_for_kind,
    import_air_brakes_csv_into_state,
    parse_scheduled_points,
    render_air_brakes_panel,
    render_run_comparison_panel,
    render_telemetry_tabs,
)
from frontend.state import AppState
from hefesto.domain import (
    AirBrakeActuatorSpec,
    AirBrakeAnalyticalDragSpec,
    AirBrakeControlSpec,
    AirBrakeCsvTableDragSpec,
    AirBrakeHardwareSpec,
    ConstantDeploymentStrategy,
    FlightResult,
    ScheduledDeploymentStrategy,
    SimulationResult,
    TargetApogeeStrategy,
)

REPO_ROOT = Path(__file__).resolve().parents[2]

VALID_AIR_BRAKE_CSV = """deployment_level,mach,cd
0.0,0.0,0.0
0.0,1.0,0.0
0.5,0.0,0.62
0.5,1.0,0.74
1.0,0.0,1.25
1.0,1.0,1.45
"""

INVALID_AIR_BRAKE_CSV = """deployment_level,mach,cd
0.0,0.0,0.0
1.5,0.5,1.2
"""


def _make_sim_result(
    run_id: str,
    *,
    apogee_m: float,
    with_air_brakes: bool,
) -> SimulationResult:
    flight = FlightResult(
        apogee_agl_m=apogee_m,
        apogee_msl_m=apogee_m + 1401.0,
        apogee_time_s=24.0 if with_air_brakes else 26.7,
        flight_time_s=120.0,
        max_speed_ms=305.0,
        max_mach=0.89,
        rail_exit_velocity_ms=27.0,
        min_static_margin_calibers=2.3,
        total_impulse_ns=11500.0,
        dry_mass_kg=18.85,
        altitude_agl_series=((0.0, 0.0), (10.0, apogee_m * 0.6), (24.0, apogee_m)),
        vertical_velocity_series=((0.0, 0.0), (4.0, 290.0), (24.0, 0.0)),
        air_brake_time_s=(4.5, 6.0, 10.0) if with_air_brakes else (),
        air_brake_commanded_deployment=(0.0, 1.0, 0.5) if with_air_brakes else (),
        air_brake_actual_deployment=(0.0, 0.8, 0.5) if with_air_brakes else (),
        air_brake_cd=(0.0, 1.05, 0.65) if with_air_brakes else (),
        air_brake_max_normal_force_n=420.5 if with_air_brakes else None,
    )
    return SimulationResult(
        run_id=run_id,
        created_at_utc=datetime(2026, 11, 30, 6, 0, tzinfo=UTC),
        mission_name="air_brakes_ui_test",
        motor_name="medusa_knsb_a",
        flight=flight,
    )


def test_air_brakes_panel_renders_and_mutates_strategies_and_csv() -> None:
    async def _scenario() -> None:
        core.loop = asyncio.get_running_loop()
        state = AppState(repo_root=str(REPO_ROOT))
        state.initialize(compose_default=False)
        sig_initial = state.run_state.simulation_signature(
            state.catalog_state, state.editor_state
        )

        with Client(page("/test_air_brakes_panel")) as client:
            render_air_brakes_panel(state)
            labels = [
                str(getattr(el, "text", ""))
                for el in client.elements.values()
                if isinstance(el, ui.label)
            ]
            assert any("Hardware de Air Brakes" in text for text in labels)
            assert any("Controle de Air Brakes" in text for text in labels)

            # Install hardware and verify simulation_signature changes.
            hw = AirBrakeHardwareSpec(
                name="TestAB",
                reference_area_m2=0.012,
                drag_model=AirBrakeAnalyticalDragSpec(),
                actuator=AirBrakeActuatorSpec(max_rate_per_s=2.0, dead_time_s=0.05),
            )
            apply_air_brakes_hardware_change(state, hw)
            await asyncio.sleep(0)
            assert state.editor_state.working_rocket_spec is not None
            assert state.editor_state.working_rocket_spec.air_brakes == hw
            sig_hw = state.run_state.simulation_signature(
                state.catalog_state, state.editor_state
            )
            assert sig_hw != sig_initial

            # Cycle through constant, scheduled, and target_apogee strategies.
            for kind, expected_cls in (
                ("constant", ConstantDeploymentStrategy),
                ("scheduled", ScheduledDeploymentStrategy),
                ("target_apogee", TargetApogeeStrategy),
            ):
                ctrl = AirBrakeControlSpec(
                    enabled=True, strategy=default_strategy_for_kind(kind)
                )
                apply_air_brakes_control_change(state, ctrl)
                await asyncio.sleep(0)
                assert state.editor_state.air_brakes_control is not None
                assert isinstance(
                    state.editor_state.air_brakes_control.strategy, expected_cls
                )

            sig_ctrl = state.run_state.simulation_signature(
                state.catalog_state, state.editor_state
            )
            assert sig_ctrl != sig_hw

            # Valid 3D CSV import binds AirBrakeCsvTableDragSpec.
            import_air_brakes_csv_into_state(state, VALID_AIR_BRAKE_CSV, "custom_ab.csv")
            await asyncio.sleep(0)
            rocket = state.editor_state.working_rocket_spec
            assert rocket is not None and rocket.air_brakes is not None
            assert isinstance(rocket.air_brakes.drag_model, AirBrakeCsvTableDragSpec)
            assert len(rocket.air_brakes.drag_model.points) == 6
            assert state.editor_state.air_brakes_csv_filename == "custom_ab.csv"

            # Invalid 3D CSV raises ValueError and preserves previous valid table.
            with pytest.raises(ValueError):
                import_air_brakes_csv_into_state(state, INVALID_AIR_BRAKE_CSV, "bad_ab.csv")
            assert state.editor_state.air_brakes_csv_filename == "custom_ab.csv"

    asyncio.run(_scenario())
    assert parse_scheduled_points("4.5, 0.0; 6.5, 0.8") == ((4.5, 0.0), (6.5, 0.8))


def test_air_brakes_and_comparison_plotly_figures_handle_full_empty_and_mixed_runs() -> None:
    # Empty / None safety.
    empty_ab = build_air_brakes_figure(None)
    assert len(empty_ab.data) == 0
    empty_cmp = build_run_comparison_figure(None, None)
    assert len(empty_cmp.data) == 0

    run_no_ab = _make_sim_result("run_baseline", apogee_m=3564.3, with_air_brakes=False)
    run_with_ab = _make_sim_result("run_airbrake", apogee_m=3005.1, with_air_brakes=True)

    # Empty air-brake telemetry on baseline run.
    no_ab_fig = build_air_brakes_figure(run_no_ab.flight)
    assert len(no_ab_fig.data) == 0

    # Full air-brake telemetry on active run (3 traces + max normal force annotation).
    ab_fig = build_air_brakes_figure(run_with_ab.flight)
    assert len(ab_fig.data) == 3
    annotations = [ann.text for ann in ab_fig.layout.annotations]
    assert any("420.5 N" in str(text) for text in annotations)

    # 2-run comparison (1 without air brake + 1 with air brake).
    cmp_fig = build_run_comparison_figure(run_no_ab, run_with_ab)
    assert len(cmp_fig.data) == 4
    rows = build_run_comparison_rows(run_no_ab, run_with_ab)
    assert len(rows) == 4
    apogee_row = rows[0]
    assert apogee_row.delta == pytest.approx(3005.1 - 3564.3)
    force_row = rows[3]
    assert force_row.value_a is None
    assert force_row.value_b == pytest.approx(420.5)

    # Render telemetry tabs (with and without air brakes) and comparison panel cleanly.
    with Client(page("/test_air_brakes_charts")):
        render_telemetry_tabs(run_with_ab)
        render_telemetry_tabs(run_no_ab)
        render_run_comparison_panel(run_no_ab, run_with_ab)


def test_app_state_facade_has_zero_air_brake_properties_or_wrappers() -> None:
    source = (REPO_ROOT / "frontend" / "state" / "__init__.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    app_state_cls = next(
        node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "AppState"
    )
    air_brake_members = [
        node.name
        for node in app_state_cls.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and "air_brake" in node.name.lower()
    ]
    assert air_brake_members == [], (
        f"AppState facade must not gain air-brake properties/wrappers: {air_brake_members}"
    )
