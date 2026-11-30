"""Hardening tests for frontend components, empty telemetry charts, and _sync_controls."""

from __future__ import annotations

import asyncio
import shutil
from datetime import UTC, datetime
from pathlib import Path

import plotly.graph_objects as go
import pytest
from nicegui import Client, core
from nicegui.page import page

from frontend.components import (
    build_all_panel_figures,
    build_flight_safety_rows,
    render_execution_audit_panel,
    render_flight_safety_panel,
    render_safety_panel,
    render_simulation_metrics_summary,
    render_telemetry_tabs,
)
from frontend.pages import render_simulation_page
from frontend.state import create_app_state
from hefesto.domain import (
    FlightResult,
    FlightSafetyStatus,
    LaunchConfig,
    SimulationResult,
)
from hefesto.services import (
    MotorBallisticsError,
    build_execution_audit_report,
    evaluate_simulation_flight_safety,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _seed_workspace(tmp_path: Path) -> Path:
    shutil.copytree(REPO_ROOT / "data" / "assets", tmp_path / "data" / "assets")
    shutil.copytree(REPO_ROOT / "data" / "catalog", tmp_path / "data" / "catalog")
    return tmp_path


def _partial_result(**flight_overrides: object) -> SimulationResult:
    flight_data: dict[str, object] = {
        "apogee_agl_m": 2100.0,
        "apogee_msl_m": 3100.0,
        "apogee_time_s": 20.0,
        "flight_time_s": 95.0,
        "max_speed_ms": 220.0,
        "max_mach": 0.66,
        "rail_exit_velocity_ms": 23.0,
        "min_static_margin_calibers": 2.0,
        "total_impulse_ns": 8000.0,
        "dry_mass_kg": 15.0,
    }
    flight_data.update(flight_overrides)
    return SimulationResult(
        run_id="run_partial_ui",
        created_at_utc=datetime(2026, 11, 29, 16, 0, tzinfo=UTC),
        mission_name="partial_mission",
        motor_name="medusa_knsb_a",
        flight=FlightResult.model_validate(flight_data),
        ballistics=None,
        safety=None,
        executed_config=None,
    )


def test_plotly_charts_handle_none_empty_and_partial_series_without_errors() -> None:
    # 1. None flight & None ballistics
    figs_none = build_all_panel_figures(None, ballistics=None)
    assert len(figs_none) >= 4
    assert all(isinstance(fig, go.Figure) for fig in figs_none.values())

    # 2. FlightResult with OutputSelection.none() -> all series empty tuples
    empty_series_result = _partial_result()
    figs_empty = build_all_panel_figures(empty_series_result, ballistics=None)
    assert all(isinstance(fig, go.Figure) for fig in figs_empty.values())

    # 3. Partial series (only x_series populated, y/altitude empty; single-point speed)
    partial_series_result = _partial_result(
        x_series=((0.0, 0.0), (1.0, 10.0)),
        speed_series=((0.0, 0.0),),
    )
    figs_partial = build_all_panel_figures(partial_series_result, ballistics=None)
    assert all(isinstance(fig, go.Figure) for fig in figs_partial.values())


def test_components_render_partial_result_and_flight_safety_pass_warn_fail(tmp_path: Path) -> None:
    root = _seed_workspace(tmp_path)
    partial = _partial_result()
    audit = build_execution_audit_report(partial, repo_root=root)

    # PASS vs FAIL flight safety reports
    pass_report = evaluate_simulation_flight_safety(partial)
    assert pass_report.overall_status == FlightSafetyStatus.PASS
    pass_rows = build_flight_safety_rows(pass_report)
    assert any(r.status_label == "APROVADO" for r in pass_rows)
    assert any(r.status_label == "NÃO AVALIADO" for r in pass_rows)

    fail_result = _partial_result(
        rail_exit_velocity_ms=10.0,
        min_static_margin_calibers=0.5,
        out_of_rail_static_margin_calibers=0.5,
        total_impact_speed_ms=14.0,
    )
    fail_report = evaluate_simulation_flight_safety(fail_result)
    assert fail_report.overall_status == FlightSafetyStatus.FAIL
    fail_rows = build_flight_safety_rows(fail_report)
    assert any(r.status_label == "REPROVADO" for r in fail_rows)

    comp_page = page("/test-components-hardening")
    with Client(comp_page) as client:
        render_flight_safety_panel(None)
        render_flight_safety_panel(pass_report)
        render_flight_safety_panel(fail_report)
        render_safety_panel(None)
        render_execution_audit_panel(None)
        render_execution_audit_panel(audit)
        render_simulation_metrics_summary(partial)
        render_telemetry_tabs(partial, ballistics=None)
        texts = [el.text for el in client.elements.values() if hasattr(el, "text") and el.text]
        assert any("APROVADO" in t for t in texts)
        assert any("REPROVADO" in t for t in texts)
    client.delete()


@pytest.mark.anyio
async def test_simulation_page_sync_controls_updates_widgets_on_set_simulation_config(
    tmp_path: Path,
) -> None:
    root = _seed_workspace(tmp_path)
    state = create_app_state(repo_root=str(root), initialize=True)
    core.loop = asyncio.get_running_loop()

    sim_page = page("/test-sync-controls-programmatic")
    with Client(sim_page) as client:
        sim_root = render_simulation_page(state)

        base_cfg = state.compose_config()
        updated_rocket = base_cfg.mission.rocket.model_copy(
            update={"dry_mass_override_kg": 21.75}
        )
        updated_launch = LaunchConfig(
            inclination_deg=83.5,
            heading_deg=210.0,
            rail_length_m=8.5,
            max_time_s=420.0,
            terminate_on_apogee=True,
            ode_solver="RK45",
        )
        updated_cfg = base_cfg.model_copy(
            update={
                "mission": base_cfg.mission.model_copy(
                    update={"rocket": updated_rocket, "launch": updated_launch}
                ),
                "mass_mode": "measured",
                "fin_geometry_mode": "trapezoidal",
                "drag_factor": 1.25,
                "thrust_factor": 0.92,
            }
        )

        # Programmatic config mutation must sync every control without triggering event loops.
        state.set_simulation_config(updated_cfg)
        await asyncio.sleep(0)

        by_label: dict[str, object] = {
            el._props["label"]: getattr(el, "value", None)
            for el in client.elements.values()
            if hasattr(el, "_props") and "label" in el._props
        }
        assert by_label["Inclinação da Rampa (°)"] == pytest.approx(83.5)
        assert by_label["Azimute / Heading (°)"] == pytest.approx(210.0)
        assert by_label["Comprimento do Trilho (m)"] == pytest.approx(8.5)
        assert by_label["Tempo Máx. Simulação (s)"] == pytest.approx(420.0)
        assert by_label["Fator de Arrasto (drag_factor)"] == pytest.approx(1.25)
        assert by_label["Fator de Empuxo (thrust_factor)"] == pytest.approx(0.92)
        assert by_label["Modo de Massa (MassMode)"] == "measured"
        assert by_label["Massa Seca Medida (kg)"] == pytest.approx(21.75)
        assert by_label["Geometria das Aletas (FinGeometryMode)"] == "trapezoidal"
        assert by_label["Integrador ODE"] == "RK45"
        # State values must remain untouched (no feedback loop rollback/mutation).
        assert state.drag_factor == pytest.approx(1.25)
        assert state.thrust_factor == pytest.approx(0.92)
        assert state.mass_mode == "measured"
        assert state.fin_geometry_mode == "trapezoidal"

        sim_root.delete()
    client.delete()


@pytest.mark.parametrize(
    ("exc", "expected_stage"),
    [
        (MotorBallisticsError("Sync ballistics crash"), "ballistics"),
        (RuntimeError("Sync unexpected crash"), "simulation"),
    ],
)
def test_sync_run_methods_align_error_handling_with_async_flows(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    exc: Exception,
    expected_stage: str,
) -> None:
    from frontend.state import run_state as run_state_mod

    root = _seed_workspace(tmp_path)
    state = create_app_state(repo_root=str(root), initialize=True)
    previous = _partial_result().model_copy(update={"executed_config": state.compose_config()})
    state.run_state.last_result = previous

    def _boom(*_args: object, **_kwargs: object) -> object:
        raise exc

    monkeypatch.setattr(run_state_mod, "run_deterministic", _boom)
    assert state.run_simulation() is None
    assert state.is_running is False
    assert state.last_error_stage == expected_stage
    assert state.last_error is not None
    assert state.run_state.last_result == previous

    monkeypatch.setattr(run_state_mod, "run_ballistics_check", _boom)
    assert state.run_motor_check() is None
    assert not state.is_running
    assert state.last_error_stage == expected_stage
    assert state.last_error is not None
    assert state.run_state.last_result == previous
