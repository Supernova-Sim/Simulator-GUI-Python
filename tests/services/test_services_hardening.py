"""Surgical hardening tests for motor, rocket, run, catalog, and safety services."""

from __future__ import annotations

import pickle
import shutil
from datetime import UTC, datetime
from pathlib import Path

import pytest

from hefesto.domain import (
    DragCurveSpec,
    FlightResult,
    FlightSafetyStatus,
    MotorOverride,
    SimulationResult,
)
from hefesto.services import (
    DEFAULT_MOTOR_ID,
    DEFAULT_ROCKET_ID,
    MotorBallisticsError,
    SimulationServiceError,
    auto_size_rocket_motor_casing,
    build_execution_audit_report,
    build_motor_spec,
    delete_run_snapshot,
    evaluate_simulation_flight_safety,
    import_rasaero_drag_csv,
    inspect_catalog_database,
    interpolate_drag_curve,
    list_run_snapshots,
    load_motor_preset,
    load_rocket_spec,
    load_run_snapshot,
    preview_rocket_drag_curves,
    run_motor_ballistics_for_preset,
    save_run_snapshot,
    update_rocket_motor_casing_length,
    validate_motor_overrides,
    with_analytical_drag,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _seed_workspace(tmp_path: Path) -> Path:
    shutil.copytree(REPO_ROOT / "data" / "assets", tmp_path / "data" / "assets")
    shutil.copytree(REPO_ROOT / "data" / "catalog", tmp_path / "data" / "catalog")
    return tmp_path


def _legacy_sim_result(run_id: str = "run_legacy_001") -> SimulationResult:
    return SimulationResult(
        run_id=run_id,
        created_at_utc=datetime(2026, 11, 29, 15, 0, tzinfo=UTC),
        mission_name="legacy_mission",
        motor_name="unknown_deleted_motor",
        flight=FlightResult(
            apogee_agl_m=2400.0,
            apogee_msl_m=3400.0,
            apogee_time_s=21.0,
            flight_time_s=110.0,
            max_speed_ms=240.0,
            max_mach=0.72,
            rail_exit_velocity_ms=22.0,
            min_static_margin_calibers=1.9,
            total_impulse_ns=8500.0,
            dry_mass_kg=16.0,
        ),
        ballistics=None,
        safety=None,
        executed_config=None,
    )


# ---------------------------------------------------------------------------
# motor_service.py
# ---------------------------------------------------------------------------


def test_motor_service_encapsulates_openmotor_failure_in_picklable_motor_ballistics_error(
    tmp_path: Path,
) -> None:
    root = _seed_workspace(tmp_path)

    with pytest.raises(MotorBallisticsError) as exc_info:
        run_motor_ballistics_for_preset(
            DEFAULT_MOTOR_ID,
            overrides=(MotorOverride(path="nozzle.throat", value=0.0),),
            repo_root=root,
        )

    err = exc_info.value
    assert isinstance(err, SimulationServiceError)
    assert err.stage == "ballistics"
    assert len(err.alerts) >= 1
    restored = pickle.loads(pickle.dumps(err))
    assert isinstance(restored, MotorBallisticsError)
    assert restored.stage == "ballistics"
    assert restored.alerts == err.alerts


def test_motor_service_rejects_invalid_overrides_eng_only_and_incomplete_presets(
    tmp_path: Path,
) -> None:
    root = _seed_workspace(tmp_path)

    # Overrides forbidden when motor_asset is missing.
    with pytest.raises(ValueError, match="motor_asset"):
        validate_motor_overrides(
            (MotorOverride(path="nozzle.throat", value=0.03),),
            has_motor_asset=False,
            motor_name="eng_only",
        )
    # Unknown override path rejected by whitelist.
    with pytest.raises(ValueError, match="Unknown OpenMotor"):
        validate_motor_overrides(
            (MotorOverride(path="nozzle.nonexistent", value=1.0),),
            has_motor_asset=True,
        )
    # .eng-only preset cannot run OpenMotor ballistics.
    with pytest.raises(ValueError, match="no .ric motor_asset"):
        run_motor_ballistics_for_preset("medusa_n3174", repo_root=root)

    # build_motor_spec without .ric simulation requires nozzle, density, fallback_grains.
    eng_preset = load_motor_preset("medusa_n3174", repo_root=root)
    with pytest.raises(ValueError, match="nozzle"):
        build_motor_spec(eng_preset.model_copy(update={"nozzle": None}), repo_root=root)
    with pytest.raises(ValueError, match="propellant_density_kg_m3"):
        build_motor_spec(
            eng_preset.model_copy(update={"propellant_density_kg_m3": None}), repo_root=root
        )
    with pytest.raises(ValueError, match="fallback_grains"):
        build_motor_spec(eng_preset.model_copy(update={"fallback_grains": ()}), repo_root=root)


# ---------------------------------------------------------------------------
# rocket_service.py
# ---------------------------------------------------------------------------


def test_rocket_service_drag_sources_interpolation_and_casing_extremes(tmp_path: Path) -> None:
    root = _seed_workspace(tmp_path)
    rocket = load_rocket_spec(DEFAULT_ROCKET_ID, repo_root=root)

    # 1. legacy_csv preview
    legacy_tbl = preview_rocket_drag_curves(rocket)
    assert legacy_tbl.source == "legacy_csv"

    # 2. analytical preview
    analytical_rkt = with_analytical_drag(rocket.model_copy(update={"drag_source": "analytical"}))
    analytical_tbl = preview_rocket_drag_curves(analytical_rkt)
    assert analytical_tbl.source == "analytical"

    # 3. ork_sim preview with mismatched power_off / power_on grids merges cleanly
    ork_rkt = rocket.model_copy(
        update={
            "drag_source": "ork_sim",
            "power_off_drag": DragCurveSpec(points=((0.0, 0.45), (1.0, 0.75))),
            "power_on_drag": DragCurveSpec(points=((0.0, 0.40), (0.5, 0.55), (1.0, 0.70))),
        }
    )
    ork_tbl = preview_rocket_drag_curves(ork_rkt)
    assert ork_tbl.source == "ork_sim"
    assert ork_tbl.mach == [0.0, 0.5, 1.0]
    assert ork_tbl.cd_power_off[1] == pytest.approx(0.60)

    # 4. rasaero_csv import + error guards
    rasaero = (
        "Mach Number,Angle of Attack (alpha),CD Power-Off,CD Power-On\n"
        "0.20,0.00,0.46,0.44\n"
        "0.80,0.00,0.58,0.55\n"
    )
    ras_rkt = import_rasaero_drag_csv(rocket, rasaero, filename="test.cs", alpha_deg=0.0)
    assert ras_rkt.drag_source == "rasaero_csv"
    assert preview_rocket_drag_curves(ras_rkt).source == "rasaero_csv"

    with pytest.raises(ValueError, match="empty"):
        import_rasaero_drag_csv(rocket, "   ", filename="empty.cs")
    with pytest.raises(ValueError, match="alpha=0"):
        import_rasaero_drag_csv(rocket, rasaero, filename="test.cs", alpha_deg=4.0)

    # interpolate_drag_curve clamping & validation
    assert interpolate_drag_curve([0.2, 0.8], [0.4, 0.7], 0.0) == pytest.approx(0.4)
    assert interpolate_drag_curve([0.2, 0.8], [0.4, 0.7], 2.0) == pytest.approx(0.7)
    assert interpolate_drag_curve([0.2, 0.8], [0.4, 0.7], 0.5) == pytest.approx(0.55)
    with pytest.raises(ValueError, match="at least 2"):
        interpolate_drag_curve([0.2], [0.4], 0.2)

    # Casing resize edge guards & overflow warning
    casing = rocket.motor.casing
    with pytest.raises(ValueError, match="Folga interna"):
        update_rocket_motor_casing_length(rocket, casing.length_m, internal_clearance_m=-0.01)
    with pytest.raises(ValueError, match="Folga interna"):
        update_rocket_motor_casing_length(rocket, 0.50, internal_clearance_m=0.50)
    with pytest.raises(ValueError, match="Espessura"):
        update_rocket_motor_casing_length(rocket, casing.length_m, wall_thickness_m=0.0)
    with pytest.raises(ValueError, match="Separação"):
        update_rocket_motor_casing_length(rocket, casing.length_m + 0.05, grain_separation_m=-0.01)

    short_rkt, short_res = update_rocket_motor_casing_length(rocket, 0.85, mode="tubular_delta")
    assert short_rkt.motor.casing.length_m == pytest.approx(0.85)
    assert any("excede" in w for w in short_res.warnings)

    with pytest.raises(ValueError, match="target_safety_factor"):
        auto_size_rocket_motor_casing(rocket, target_safety_factor=1.5, min_safety_factor=2.0)


# ---------------------------------------------------------------------------
# run_service.py, catalog_service.py, and safety_service.py
# ---------------------------------------------------------------------------


def test_run_catalog_and_safety_services_handle_corrupt_and_partial_snapshots(
    tmp_path: Path,
) -> None:
    root = _seed_workspace(tmp_path)
    legacy = _legacy_sim_result("run_partial_001")
    save_run_snapshot(legacy, repo_root=root)

    runs_dir = root / "data" / "runs"
    (runs_dir / "broken_json.json").write_text("{corrupt", encoding="utf-8")
    (runs_dir / "bad_schema.json").write_text('{"run_id": "x"}', encoding="utf-8")

    # Listing skips corrupt snapshots cleanly; valid snapshot loads and deletes.
    summaries = list_run_snapshots(repo_root=root)
    assert [s.run_id for s in summaries] == ["run_partial_001"]
    assert load_run_snapshot("run_partial_001", repo_root=root) == legacy

    # Catalog database inspection reports invalid_run_snapshots alongside valid ones.
    db = inspect_catalog_database(repo_root=root)
    assert [s.run_id for s in db.runs] == ["run_partial_001"]
    assert set(db.invalid_run_snapshots) == {"broken_json.json", "bad_schema.json"}

    # Execution audit on partial/legacy snapshot (executed_config=None) succeeds without crash.
    audit = build_execution_audit_report(legacy, repo_root=root)
    assert audit.run_id == "run_partial_001"
    assert audit.rocket_preset_id is None
    assert audit.rocket_modified_in_session is False
    assert audit.rocket_modification_notes

    # Flight safety evaluation on legacy snapshot degrades gracefully to NOT_EVALUATED.
    flight_safety = evaluate_simulation_flight_safety(legacy)
    by_key = {c.key: c for c in flight_safety.checks}
    assert by_key["fin_flutter"].status == FlightSafetyStatus.NOT_EVALUATED
    assert by_key["twr"].status == FlightSafetyStatus.NOT_EVALUATED
    assert by_key["static_margin"].status == FlightSafetyStatus.PASS

    delete_run_snapshot("run_partial_001", repo_root=root)
    assert list_run_snapshots(repo_root=root) == ()
