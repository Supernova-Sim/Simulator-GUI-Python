"""Focused unit tests for frontend.state sub-states, StateTopic isolation, and race guards."""

from __future__ import annotations

import shutil
from datetime import UTC, datetime
from pathlib import Path

import pytest
from nicegui import Client
from nicegui.page import page

from frontend.pages import (
    execute_simulation_async,
    render_config_page,
    render_history_page,
    render_simulation_page,
)
from frontend.state import (
    MAX_COMPARISON_RUNS,
    HistoryState,
    StateTopic,
    create_app_state,
)
from hefesto.domain import (
    FlightResult,
    LaunchConfig,
    PointMassComponent,
    SimulationResult,
    SurfaceFinish,
)
from hefesto.services import recalculate_rocket_structure

REPO_ROOT = Path(__file__).resolve().parents[2]


def _seed_isolated_workspace(tmp_path: Path) -> Path:
    shutil.copytree(REPO_ROOT / "data" / "assets", tmp_path / "data" / "assets")
    shutil.copytree(REPO_ROOT / "data" / "catalog", tmp_path / "data" / "catalog")
    return tmp_path


def _dummy_simulation_result() -> SimulationResult:
    return SimulationResult(
        run_id="run_test_stale",
        created_at_utc=datetime(2026, 11, 29, 12, 0, tzinfo=UTC),
        mission_name="test_mission",
        motor_name="medusa_knsb_a",
        flight=FlightResult(
            apogee_agl_m=3600.0,
            apogee_msl_m=4900.0,
            apogee_time_s=25.0,
            flight_time_s=25.0,
            max_speed_ms=310.0,
            max_mach=0.91,
            rail_exit_velocity_ms=26.5,
            min_static_margin_calibers=2.2,
            total_impulse_ns=11600.0,
            dry_mass_kg=18.85,
        ),
    )


def test_state_topic_isolation_between_editor_history_catalog_and_all(tmp_path: Path) -> None:
    root = _seed_isolated_workspace(tmp_path)
    state = create_app_state(repo_root=str(root), initialize=True)

    counts = {"editor": 0, "history": 0, "catalog": 0, "simulation": 0, "all": 0}
    state.subscribe(
        lambda: counts.__setitem__("editor", counts["editor"] + 1),
        topics={StateTopic.EDITOR},
    )
    state.subscribe(
        lambda: counts.__setitem__("history", counts["history"] + 1),
        topics={StateTopic.HISTORY},
    )
    state.subscribe(
        lambda: counts.__setitem__("catalog", counts["catalog"] + 1),
        topics={StateTopic.CATALOG},
    )
    state.subscribe(
        lambda: counts.__setitem__("simulation", counts["simulation"] + 1),
        topics={StateTopic.SIMULATION},
    )
    state.subscribe(lambda: counts.__setitem__("all", counts["all"] + 1))

    # Pure EDITOR notification must never trigger HISTORY, CATALOG, or SIMULATION.
    state.notify(StateTopic.EDITOR)
    assert counts == {"editor": 1, "history": 0, "catalog": 0, "simulation": 0, "all": 1}

    # Mutating editor_state via facade updates EDITOR (+ SIMULATION invalidation), never HISTORY.
    state.set_working_surface_finish(SurfaceFinish.ROUGH)
    assert counts["editor"] == 2
    assert counts["history"] == 0
    assert counts["catalog"] == 0
    assert counts["simulation"] == 1
    assert counts["all"] == 2

    # Mutating HISTORY never triggers EDITOR, CATALOG, or SIMULATION.
    state.refresh_runs()
    assert counts["editor"] == 2
    assert counts["history"] == 1
    assert counts["catalog"] == 0
    assert counts["simulation"] == 1
    assert counts["all"] == 3

    # Mutating CATALOG never triggers EDITOR or HISTORY.
    state.refresh_catalog()
    assert counts["editor"] == 2
    assert counts["history"] == 1
    assert counts["catalog"] == 1
    assert counts["simulation"] == 1
    assert counts["all"] == 4

    # Default notify() broadcasts StateTopic.ALL to every active listener.
    state.notify()
    assert counts == {"editor": 3, "history": 2, "catalog": 2, "simulation": 2, "all": 5}


def test_unsubscribe_and_sub_pages_dead_container_pruning(tmp_path: Path) -> None:
    root = _seed_isolated_workspace(tmp_path)
    state = create_app_state(repo_root=str(root), initialize=True)

    hits: list[str] = []
    unsub = state.subscribe(lambda: hits.append("direct"), topics={StateTopic.EDITOR})
    assert state.listener_count == 1

    state.notify(StateTopic.EDITOR)
    assert hits == ["direct"]

    # Unsubscribe is effective and idempotent.
    unsub()
    unsub()
    assert state.listener_count == 0
    state.notify(StateTopic.EDITOR)
    assert hits == ["direct"]

    # Dead owner (e.g., deleted ui.sub_pages root) is pruned automatically without invoking.
    alive = [True]
    state.subscribe(
        lambda: hits.append("scoped"),
        topics={StateTopic.SIMULATION},
        is_alive=lambda: alive[0],
    )
    state.notify(StateTopic.SIMULATION)
    assert hits == ["direct", "scoped"]

    alive[0] = False
    state.notify(StateTopic.SIMULATION)
    assert hits == ["direct", "scoped"]
    assert state.listener_count == 0

    # Simulating ui.sub_pages navigation: deleting rendered page containers prunes listeners.
    nav_page = page("/test-subpages-cleanup")
    with Client(nav_page) as client:
        sim_root = render_simulation_page(state)
        assert state.listener_count >= 2  # simulation_page + motor_overrides_editor
        sim_root.delete()
        assert state.listener_count == 0

        cfg_root = render_config_page(state)
        # config_page + motor_overrides_editor + air_brakes_panel + rocket_blueprint
        assert state.listener_count == 4
        cfg_root.delete()

        hist_root = render_history_page(state)
        # Mounting history_page prunes dead config_page listeners during subscribe().
        assert state.listener_count == 1
        hist_root.delete()

        # Notifying after all containers are deleted must invoke zero callbacks.
        state.notify(StateTopic.ALL)
        assert state.listener_count == 0
    client.delete()


@pytest.mark.anyio
async def test_stale_result_discarded_when_editor_state_changes_during_async_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from frontend.pages import simulation_page

    root = _seed_isolated_workspace(tmp_path)
    state = create_app_state(repo_root=str(root), initialize=True)
    state.launch_config = LaunchConfig(terminate_on_apogee=True)
    notices: list[tuple[str, str | None]] = []

    def _notify(message: object, **kwargs: object) -> None:
        notices.append((str(message), str(kwargs.get("type")) if kwargs.get("type") else None))

    dummy_result = _dummy_simulation_result()

    async def _fake_cpu_bound(*_args: object, **_kwargs: object) -> SimulationResult:
        # Simulate user editing the rocket structure in editor_state while worker runs.
        working = state.ensure_working_rocket()
        edited = recalculate_rocket_structure(
            working.model_copy(
                update={
                    "components": (
                        *working.components,
                        PointMassComponent(name="Mid-Run Payload", mass_kg=0.35, position_m=1.0),
                    )
                }
            )
        )
        state.update_working_rocket(edited)
        return dummy_result

    monkeypatch.setattr(simulation_page.ui, "notify", _notify)
    monkeypatch.setattr(simulation_page.run, "cpu_bound", _fake_cpu_bound)

    result = await execute_simulation_async(state)

    assert result is None
    assert state.run_state.last_result is None
    assert state.run_state.last_flight_safety is None
    assert state.run_state.last_audit is None
    assert not state.run_state.is_running
    assert "descartado" in state.run_state.status_message.lower()
    assert notices and notices[-1][1] == "warning"


def test_run_state_commit_rejects_mismatched_token_and_history_comparison_slots(
    tmp_path: Path,
) -> None:
    root = _seed_isolated_workspace(tmp_path)
    state = create_app_state(repo_root=str(root), initialize=True)
    cfg = state.compose_config()
    sig = state.simulation_signature()
    token_1 = state.run_state.begin_run(status_message="Run 1")
    token_2 = state.run_state.begin_run(status_message="Run 2")
    assert token_2 > token_1

    # Even with identical signature, an older run token must be rejected.
    committed = state.run_state.commit_simulation_result(
        _dummy_simulation_result(),
        config=cfg,
        expected_signature=sig,
        current_signature=sig,
        token=token_1,
    )
    assert committed is False
    assert state.run_state.last_result is None

    # HistoryState structural comparison slots enforce at most 2 runs.
    history = HistoryState(repo_root=str(root))
    assert MAX_COMPARISON_RUNS == 2
    assert history.select_for_comparison("run_a") == ("run_a",)
    assert history.select_for_comparison("run_b") == ("run_a", "run_b")
    with pytest.raises(ValueError, match="2"):
        history.select_for_comparison("run_c")
    assert history.toggle_comparison("run_a") == ("run_b",)
    assert history.toggle_comparison("run_c") == ("run_b", "run_c")
    history.clear_comparison()
    assert history.comparison_run_ids == ()


def test_gui_initial_launch_config_defaults() -> None:
    state = create_app_state(initialize=False)
    assert state.launch_config.inclination_deg == pytest.approx(84.0)
    assert state.launch_config.heading_deg == pytest.approx(270.0)
    assert state.launch_config.rail_length_m == pytest.approx(6.48)
