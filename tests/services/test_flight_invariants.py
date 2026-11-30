"""Surgical 6-DOF deterministic flight invariants using IsaAtmosphereSpec (no .nc files)."""

from __future__ import annotations

import shutil
from pathlib import Path

from hefesto.domain import (
    IsaAtmosphereSpec,
    LaunchConfig,
    OutputSelection,
)
from hefesto.services import (
    DEFAULT_MOTOR_ID,
    DEFAULT_ROCKET_ID,
    DEFAULT_SITE_ID,
    compose_simulation_config,
    run_deterministic,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _seed_workspace_without_netcdf(tmp_path: Path) -> Path:
    """Create an isolated workspace containing zero .nc atmosphere files."""
    shutil.copytree(
        REPO_ROOT / "data" / "assets" / "motors",
        tmp_path / "data" / "assets" / "motors",
    )
    shutil.copytree(REPO_ROOT / "data" / "assets" / "drag", tmp_path / "data" / "assets" / "drag")
    (tmp_path / "data" / "assets" / "atmosphere").mkdir(parents=True, exist_ok=True)
    shutil.copytree(REPO_ROOT / "data" / "catalog", tmp_path / "data" / "catalog")
    return tmp_path


def test_isa_deterministic_flight_runs_without_nc_and_respects_drag_and_thrust_invariants(
    tmp_path: Path,
) -> None:
    root = _seed_workspace_without_netcdf(tmp_path)
    assert list((root / "data" / "assets" / "atmosphere").glob("*.nc")) == []

    base_cfg = compose_simulation_config(
        rocket_id=DEFAULT_ROCKET_ID,
        motor_id=DEFAULT_MOTOR_ID,
        site_id=DEFAULT_SITE_ID,
        launch=LaunchConfig(inclination_deg=86.0, terminate_on_apogee=True),
        output_selection=OutputSelection.none(),
        repo_root=root,
    )
    isa = IsaAtmosphereSpec(
        elevation_m=1000.0,
        base_temperature_k=298.15,
        base_pressure_pa=90_000.0,
        wind_speed_ms=3.0,
        wind_direction_deg=270.0,
    )
    nominal_cfg = base_cfg.model_copy(
        update={"mission": base_cfg.mission.model_copy(update={"atmosphere": isa})}
    )
    high_drag_cfg = nominal_cfg.model_copy(update={"drag_factor": 1.25})
    high_thrust_cfg = nominal_cfg.model_copy(update={"thrust_factor": 1.15})

    nominal = run_deterministic(nominal_cfg, repo_root=root)
    high_drag = run_deterministic(high_drag_cfg, repo_root=root)
    high_thrust = run_deterministic(high_thrust_cfg, repo_root=root)

    assert nominal.flight.apogee_agl_m > 1000.0
    assert high_drag.flight.apogee_agl_m < nominal.flight.apogee_agl_m
    assert high_thrust.flight.apogee_agl_m > nominal.flight.apogee_agl_m
    assert not (root / "data" / "runs").exists()
