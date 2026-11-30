"""Service-level tests for static preview trace and opt-in 6-DOF CalculationTrace capture."""

from __future__ import annotations

from pathlib import Path

from hefesto.domain import (
    AirBrakeActuatorSpec,
    AirBrakeAnalyticalDragSpec,
    AirBrakeControlSpec,
    AirBrakeHardwareSpec,
    ConstantDeploymentStrategy,
    IsaAtmosphereSpec,
    LaunchConfig,
    MissionSpec,
    OutputSelection,
    SafetyLimits,
    SimulationConfig,
)
from hefesto.services import (
    DEFAULT_SITE_ID,
    build_static_calculation_trace,
    load_rocket_spec,
    load_run_snapshot,
    load_site_preset,
    run_deterministic,
    save_run_snapshot,
)


def test_build_static_calculation_trace_marks_dynamic_stages_skipped() -> None:
    rocket = load_rocket_spec("hefesto_v1")
    trace = build_static_calculation_trace(rocket, motor=rocket.motor)

    assert trace.mode == "preview"
    stage_map = {stage.stage_id: stage for stage in trace.stages}
    assert list(stage_map) == [
        "inputs",
        "motor_geometry",
        "structure_inertia",
        "aerodynamics",
        "flight_6dof",
        "safety_flutter",
    ]
    assert stage_map["inputs"].status == "ok"
    assert stage_map["motor_geometry"].status == "ok"
    assert stage_map["structure_inertia"].status == "ok"
    assert stage_map["aerodynamics"].status == "ok"
    assert stage_map["flight_6dof"].status == "skipped"
    assert stage_map["safety_flutter"].status == "skipped"
    assert any(
        step.step_id == "structure.dry_mass" for step in stage_map["structure_inertia"].steps
    )


def test_run_deterministic_capture_trace_opt_in_and_watchpoints() -> None:
    rocket = load_rocket_spec("hefesto_v1")
    site = load_site_preset(DEFAULT_SITE_ID)

    # Tight safety limit guarantees at least one real WatchpointAlert is triggered.
    tight_limits = SafetyLimits(max_chamber_pressure_pa=1.0e5)
    mission = MissionSpec(
        name="trace_isa_test",
        rocket=rocket,
        environment=site,
        launch=LaunchConfig(rail_length_m=6.0, inclination_deg=88.0, heading_deg=0.0),
        safety_limits=tight_limits,
        atmosphere=IsaAtmosphereSpec(
            elevation_m=1000.0,
            base_temperature_k=298.15,
            base_pressure_pa=90_000.0,
        ),
    )
    config = SimulationConfig(
        mission=mission,
        output_selection=OutputSelection.none(),
    )

    res_no_trace = run_deterministic(config, capture_trace=False)
    assert res_no_trace.calculation_trace is None

    res_traced = run_deterministic(config, capture_trace=True)
    assert res_traced.calculation_trace is not None
    trace = res_traced.calculation_trace
    assert trace.mode == "simulation"
    assert [stage.stage_id for stage in trace.stages] == [
        "inputs",
        "motor_geometry",
        "structure_inertia",
        "aerodynamics",
        "flight_6dof",
        "safety_flutter",
    ]
    assert all(stage.steps for stage in trace.stages)
    assert any(wp.stage_id == "safety_flutter" for wp in trace.watchpoints)
    assert res_traced.flight.apogee_agl_m == res_no_trace.flight.apogee_agl_m


def test_air_brakes_with_capture_trace_run_store_roundtrip(tmp_path: Path) -> None:
    rocket = load_rocket_spec("hefesto_v1").model_copy(
        update={
            "air_brakes": AirBrakeHardwareSpec(
                name="RoundtripAB",
                reference_area_m2=0.012,
                drag_model=AirBrakeAnalyticalDragSpec(),
                actuator=AirBrakeActuatorSpec(max_rate_per_s=2.0, dead_time_s=0.05),
            )
        }
    )
    site = load_site_preset(DEFAULT_SITE_ID)
    mission = MissionSpec(
        name="ab_trace_roundtrip",
        rocket=rocket,
        environment=site,
        launch=LaunchConfig(
            rail_length_m=6.0,
            inclination_deg=88.0,
            heading_deg=90.0,
            terminate_on_apogee=True,
        ),
        atmosphere=IsaAtmosphereSpec(
            elevation_m=1401.0,
            base_temperature_k=288.15,
            base_pressure_pa=85500.0,
        ),
        air_brakes_control=AirBrakeControlSpec(
            enabled=True,
            sampling_rate_hz=20.0,
            deploy_after_burnout_s=0.5,
            max_deploy_mach=0.85,
            strategy=ConstantDeploymentStrategy(deployment_level=0.6),
        ),
    )
    config = SimulationConfig(
        mission=mission,
        output_selection=OutputSelection(altitude_agl=True, mach=True, air_brakes=True),
    )

    result = run_deterministic(config, capture_trace=True)
    assert result.calculation_trace is not None
    assert result.flight.air_brake_time_s
    assert result.flight.air_brake_max_normal_force_n is not None
    assert result.flight.air_brake_max_normal_force_n > 0.0

    save_run_snapshot(result, repo_root=tmp_path)
    reloaded = load_run_snapshot(result.run_id, repo_root=tmp_path)

    assert reloaded.flight == result.flight
    assert reloaded.calculation_trace == result.calculation_trace
    assert reloaded.flight.air_brake_time_s == result.flight.air_brake_time_s
    assert reloaded.flight.air_brake_actual_deployment == result.flight.air_brake_actual_deployment
    assert (
        reloaded.flight.air_brake_max_normal_force_n
        == result.flight.air_brake_max_normal_force_n
    )
