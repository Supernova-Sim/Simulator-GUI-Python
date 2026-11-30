"""Resilience tests for async error handling, integrated editor_state flow, and core.loop."""

from __future__ import annotations

import asyncio
import io
import shutil
import zipfile
from datetime import UTC, datetime
from pathlib import Path

import pytest
from nicegui import Client, core
from nicegui.page import page

from frontend.pages import (
    execute_motor_check_async,
    execute_simulation_async,
    render_simulation_page,
)
from frontend.state import StateTopic, create_app_state
from hefesto.adapters.openmotor import OpenMotorSimulationError
from hefesto.domain import (
    FlightResult,
    GeometryValidationError,
    LaunchConfig,
    SimulationResult,
)
from hefesto.services import preview_ork_import

REPO_ROOT = Path(__file__).resolve().parents[2]

_INTEGRATION_ORK_XML = """<?xml version='1.0' encoding='utf-8'?>
<openrocket version="1.9">
  <rocket>
    <name>Hefesto Integrated Flow</name>
    <subcomponents>
      <stage>
        <name>Sustainer</name>
        <subcomponents>
          <nosecone>
            <name>Ogiva</name>
            <shape>lvhaack</shape>
            <length>0.42</length>
            <aftradius>0.075</aftradius>
          </nosecone>
          <bodytube>
            <name>Corpo</name>
            <length>1.30</length>
            <thickness>0.002</thickness>
            <radius>0.075</radius>
            <material type="bulk" density="1850.0">Fibra</material>
            <subcomponents>
              <trapezoidfinset>
                <name>Aletas</name>
                <fincount>4</fincount>
                <axialoffset method="bottom">0.0</axialoffset>
                <rootchord>0.24</rootchord>
                <tipchord>0.10</tipchord>
                <height>0.12</height>
                <sweeplength>0.06</sweeplength>
                <thickness>0.003</thickness>
              </trapezoidfinset>
              <railbutton>
                <name>RB</name>
                <instancecount>2</instancecount>
                <instanceseparation>0.50</instanceseparation>
                <axialoffset method="top">0.20</axialoffset>
              </railbutton>
            </subcomponents>
          </bodytube>
        </subcomponents>
      </stage>
    </subcomponents>
  </rocket>
</openrocket>
"""


def _seed_isolated_workspace(tmp_path: Path) -> Path:
    shutil.copytree(REPO_ROOT / "data" / "assets", tmp_path / "data" / "assets")
    shutil.copytree(REPO_ROOT / "data" / "catalog", tmp_path / "data" / "catalog")
    return tmp_path


def _zip_ork(xml_text: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("rocket.ork", xml_text.encode("utf-8"))
    return buf.getvalue()


def _existing_result() -> SimulationResult:
    return SimulationResult(
        run_id="run_previous_valid",
        created_at_utc=datetime(2026, 11, 29, 10, 0, tzinfo=UTC),
        mission_name="prev_mission",
        motor_name="medusa_knsb_a",
        flight=FlightResult(
            apogee_agl_m=3500.0,
            apogee_msl_m=4900.0,
            apogee_time_s=26.0,
            flight_time_s=150.0,
            max_speed_ms=300.0,
            max_mach=0.89,
            rail_exit_velocity_ms=26.0,
            min_static_margin_calibers=2.3,
            total_impulse_ns=11500.0,
            dry_mass_kg=18.85,
        ),
    )


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("exc", "expected_stage", "expected_substr"),
    [
        (GeometryValidationError("Grain stack overflow"), "geometry", "Grain stack overflow"),
        (OpenMotorSimulationError("Nozzle choked failure"), "ballistics", "Nozzle choked failure"),
        (RuntimeError("Unexpected worker crash"), "simulation", "Unexpected worker crash"),
    ],
)
async def test_execute_simulation_async_handles_worker_exceptions_without_corrupting_last_result(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    exc: Exception,
    expected_stage: str,
    expected_substr: str,
) -> None:
    from frontend.pages import simulation_page

    root = _seed_isolated_workspace(tmp_path)
    state = create_app_state(repo_root=str(root), initialize=True)
    previous = _existing_result()
    state.run_state.last_result = previous

    async def _failing_worker(*_args: object, **_kwargs: object) -> object:
        raise exc

    monkeypatch.setattr(simulation_page.run, "cpu_bound", _failing_worker)

    outcome = await execute_simulation_async(state)

    assert outcome is None
    assert state.run_state.is_running is False
    assert state.run_state.last_error is not None
    assert expected_substr in state.run_state.last_error
    assert state.run_state.last_error_stage == expected_stage
    # Previous valid result must remain intact and uncorrupted.
    assert state.run_state.last_result == previous


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("exc", "expected_stage", "expected_substr"),
    [
        (GeometryValidationError("Radial overflow"), "geometry", "Radial overflow"),
        (OpenMotorSimulationError("Bad propellant"), "ballistics", "Bad propellant"),
        (RuntimeError("Worker OOM"), "simulation", "Worker OOM"),
    ],
)
async def test_execute_motor_check_async_handles_worker_exceptions_without_corrupting_last_result(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    exc: Exception,
    expected_stage: str,
    expected_substr: str,
) -> None:
    from frontend.pages import simulation_page

    root = _seed_isolated_workspace(tmp_path)
    state = create_app_state(repo_root=str(root), initialize=True)
    previous = _existing_result()
    state.run_state.last_result = previous

    async def _failing_worker(*_args: object, **_kwargs: object) -> object:
        raise exc

    monkeypatch.setattr(simulation_page.run, "cpu_bound", _failing_worker)

    outcome = await execute_motor_check_async(state)

    assert outcome is None
    assert state.run_state.is_running is False
    assert state.run_state.last_error is not None
    assert expected_substr in state.run_state.last_error
    assert state.run_state.last_error_stage == expected_stage
    assert state.run_state.last_result == previous


@pytest.mark.anyio
async def test_integrated_editor_flow_ork_casing_drag_reflects_in_compose_and_simulation_page(
    tmp_path: Path,
) -> None:
    root = _seed_isolated_workspace(tmp_path)
    state = create_app_state(repo_root=str(root), initialize=True)
    state.launch_config = LaunchConfig(terminate_on_apogee=True)

    # 1. Import .ork into editor_state
    preview = preview_ork_import(
        _zip_ork(_INTEGRATION_ORK_XML),
        base_motor_id="medusa_knsb_a",
        power_off_drag_asset="power_off.csv",
        power_on_drag_asset="power_on.csv",
        repo_root=root,
    )
    state.update_working_rocket(preview.rocket_spec)

    # 2. Resize motor casing in editor_state
    base_len = state.ensure_working_rocket().motor.casing.length_m
    resized = state.apply_motor_casing_update(
        new_length_m=base_len + 0.15,
        mode="tubular_delta",
        material_density_kg_m3=2700.0,
    )
    assert resized.delta_mass_kg > 0.0

    # 3. Switch drag source to legacy_csv and back to analytical
    state.set_working_drag_source("legacy_csv")
    assert state.ensure_working_rocket().drag_source == "legacy_csv"
    state.set_working_drag_source("analytical")
    assert state.ensure_working_rocket().drag_source == "analytical"

    # 4. compose_config reflects all three mutations
    cfg = state.compose_config()
    assert cfg.mission.rocket.name == "Hefesto Integrated Flow"
    assert cfg.mission.rocket.motor.casing.length_m == pytest.approx(base_len + 0.15)
    assert cfg.mission.rocket.drag_source == "analytical"

    # 5. Mounted simulation_page reflects editor banner updates on StateTopic.EDITOR
    core.loop = asyncio.get_running_loop()
    sim_page = page("/test-integrated-editor-banner")
    with Client(sim_page) as client:
        sim_root = render_simulation_page(state)
        labels_before = [
            el.text for el in client.elements.values() if hasattr(el, "text") and el.text
        ]
        assert any("Hefesto Integrated Flow" in text for text in labels_before)
        assert any("alterações não salvas" in text for text in labels_before)

        # Pure EDITOR notification (e.g. marking saved) refreshes the custom-rocket banner.
        state.editor_state.is_dirty = False
        state.notify(StateTopic.EDITOR)
        await asyncio.sleep(0)
        labels_after = [
            el.text for el in client.elements.values() if hasattr(el, "text") and el.text
        ]
        assert any("Hefesto Integrated Flow" in text for text in labels_after)
        assert not any("alterações não salvas" in text for text in labels_after)
        sim_root.delete()
    client.delete()


def test_core_loop_isolation_recovers_after_closed_event_loop_leak(tmp_path: Path) -> None:
    """Verify conftest resets closed core.loop so sync NiceGUI Client tests never crash."""
    root = _seed_isolated_workspace(tmp_path)
    state = create_app_state(repo_root=str(root), initialize=True)

    # Simulate the exact leak left by nicegui_reset_globals() after an anyio test closes its loop.
    leaked_loop = asyncio.new_event_loop()
    leaked_loop.close()
    core.loop = leaked_loop
    assert core.loop.is_closed()

    # Resetting via core.reset() (as done by tests/frontend/conftest.py) restores clean sync usage.
    core.reset()
    assert core.loop is None

    sync_page = page("/test-sync-after-closed-loop")
    with Client(sync_page) as client:
        sim_root = render_simulation_page(state)
        sim_root.delete()
    client.delete()
