"""6-DOF RocketPy flight invariants and golden baseline tests for Air Brakes (Phase 4A)."""

from __future__ import annotations

import json
from bisect import bisect_right
from pathlib import Path

import pytest

from hefesto.domain import (
    AirBrakeActuatorSpec,
    AirBrakeAnalyticalDragSpec,
    AirBrakeControlSpec,
    AirBrakeCsvTableDragSpec,
    AirBrakeHardwareSpec,
    ConstantDeploymentStrategy,
    FlightResult,
    IsaAtmosphereSpec,
    LaunchConfig,
    MissionSpec,
    OutputSelection,
    ScheduledDeploymentStrategy,
    SimulationConfig,
    TargetApogeeStrategy,
)
from hefesto.services import (
    SimulationServiceError,
    build_mission_from_selection,
    run_deterministic,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
GOLDEN_AIR_BRAKES_PATH = REPO_ROOT / "tests" / "golden" / "air_brakes_baseline.json"

_ISA_ATMOSPHERE = IsaAtmosphereSpec(
    elevation_m=1401.0,
    base_temperature_k=288.15,
    base_pressure_pa=85500.0,
    wind_speed_ms=0.0,
    wind_direction_deg=0.0,
)

_DEFAULT_LAUNCH = LaunchConfig(
    inclination_deg=88.0,
    heading_deg=90.0,
    rail_length_m=6.0,
    terminate_on_apogee=True,
)


def _default_hardware(
    *,
    max_rate_per_s: float = 2.0,
    dead_time_s: float = 0.05,
) -> AirBrakeHardwareSpec:
    return AirBrakeHardwareSpec(
        name="HefestoAirBrakes",
        reference_area_m2=0.012,
        override_rocket_drag=False,
        drag_model=AirBrakeAnalyticalDragSpec(cd_max=1.28, compressibility_factor=0.15),
        actuator=AirBrakeActuatorSpec(
            max_rate_per_s=max_rate_per_s,
            dead_time_s=dead_time_s,
            clamp=True,
        ),
    )


def _build_isa_mission(
    *,
    hardware: AirBrakeHardwareSpec | None,
    control: AirBrakeControlSpec | None,
) -> MissionSpec:
    base = build_mission_from_selection(
        rocket_id="hefesto_v1",
        motor_id="medusa_knsb_a",
        site_id="irec_oper",
        launch=_DEFAULT_LAUNCH,
        mission_name="air_brakes_isa_test",
    )
    rocket = base.rocket.model_copy(update={"air_brakes": hardware})
    return base.model_copy(
        update={
            "rocket": rocket,
            "atmosphere": _ISA_ATMOSPHERE,
            "air_brakes_control": control,
        }
    )


def _run_isa(
    *,
    hardware: AirBrakeHardwareSpec | None,
    control: AirBrakeControlSpec | None,
) -> FlightResult:
    mission = _build_isa_mission(hardware=hardware, control=control)
    config = SimulationConfig(
        mission=mission,
        output_selection=OutputSelection(altitude_agl=True, mach=True, air_brakes=True),
    )
    return run_deterministic(config).flight


def _interpolate_series(series: tuple[tuple[float, float], ...], t_query: float) -> float:
    if t_query <= series[0][0]:
        return series[0][1]
    if t_query >= series[-1][0]:
        return series[-1][1]
    times = [pt[0] for pt in series]
    idx = bisect_right(times, t_query)
    t0, y0 = series[idx - 1]
    t1, y1 = series[idx]
    if t1 <= t0:
        return y0
    return y0 + (y1 - y0) * (t_query - t0) / (t1 - t0)


def test_air_brakes_enabled_without_hardware_raises_clear_service_error() -> None:
    control = AirBrakeControlSpec(
        enabled=True,
        strategy=ConstantDeploymentStrategy(deployment_level=0.5),
    )
    mission = _build_isa_mission(hardware=None, control=control)
    with pytest.raises(SimulationServiceError, match="air_brakes") as exc_info:
        run_deterministic(SimulationConfig(mission=mission))
    assert exc_info.value.stage == "air_brakes"


def test_air_brakes_noop_identity_and_monotonicity() -> None:
    hardware = _default_hardware()

    no_ab = _run_isa(hardware=None, control=None)
    disabled = _run_isa(
        hardware=hardware,
        control=AirBrakeControlSpec(
            enabled=False,
            strategy=ConstantDeploymentStrategy(deployment_level=1.0),
        ),
    )
    deploy_0 = _run_isa(
        hardware=hardware,
        control=AirBrakeControlSpec(
            enabled=True,
            sampling_rate_hz=20.0,
            deploy_after_burnout_s=0.5,
            max_deploy_mach=0.85,
            strategy=ConstantDeploymentStrategy(deployment_level=0.0),
        ),
    )
    deploy_05 = _run_isa(
        hardware=hardware,
        control=AirBrakeControlSpec(
            enabled=True,
            sampling_rate_hz=20.0,
            deploy_after_burnout_s=0.5,
            max_deploy_mach=0.85,
            strategy=ConstantDeploymentStrategy(deployment_level=0.5),
        ),
    )
    deploy_10 = _run_isa(
        hardware=hardware,
        control=AirBrakeControlSpec(
            enabled=True,
            sampling_rate_hz=20.0,
            deploy_after_burnout_s=0.5,
            max_deploy_mach=0.85,
            strategy=ConstantDeploymentStrategy(deployment_level=1.0),
        ),
    )

    # Disabled air brakes must be bit-for-bit identical to no air brakes.
    assert disabled.apogee_agl_m == no_ab.apogee_agl_m
    assert disabled.apogee_time_s == no_ab.apogee_time_s
    assert disabled.air_brake_time_s == ()
    assert disabled.air_brake_max_normal_force_n is None

    # Active controller with deployment_level=0.0 reproduces no-air-brake apogee.
    assert deploy_0.apogee_agl_m == pytest.approx(no_ab.apogee_agl_m, abs=1e-2)
    assert deploy_0.air_brake_max_normal_force_n == pytest.approx(0.0, abs=1e-9)

    # Strict monotonicity of apogee and normal force across deployment levels.
    assert deploy_0.apogee_agl_m > deploy_05.apogee_agl_m > deploy_10.apogee_agl_m
    assert deploy_05.air_brake_max_normal_force_n is not None
    assert deploy_10.air_brake_max_normal_force_n is not None
    assert deploy_10.air_brake_max_normal_force_n > deploy_05.air_brake_max_normal_force_n > 0.0


def test_air_brakes_interlocks_and_slew_rate_in_real_flight() -> None:
    max_rate = 1.5
    deploy_after_burnout_s = 0.5
    max_deploy_mach = 0.75
    hardware = _default_hardware(max_rate_per_s=max_rate, dead_time_s=0.05)
    control = AirBrakeControlSpec(
        enabled=True,
        sampling_rate_hz=20.0,
        time_overshoot=True,
        deploy_after_burnout_s=deploy_after_burnout_s,
        max_deploy_mach=max_deploy_mach,
        min_deploy_altitude_m=0.0,
        strategy=ConstantDeploymentStrategy(deployment_level=1.0),
    )
    mission = _build_isa_mission(hardware=hardware, control=control)
    burnout_time_s = float(mission.rocket.motor.burn_time_s[1])
    flight = run_deterministic(
        SimulationConfig(
            mission=mission,
            output_selection=OutputSelection(altitude_agl=True, mach=True, air_brakes=True),
        )
    ).flight

    times = flight.air_brake_time_s
    actuals = flight.air_brake_actual_deployment
    assert len(times) > 20
    assert max(actuals) == pytest.approx(1.0, abs=1e-6)

    # 1. Interlocks: actual deployment stays 0.0 during burn+delay and while Mach > max.
    # Use a small interpolation margin for Mach since flight.mach_number is sampled on solver nodes.
    unlock_time_s = burnout_time_s + deploy_after_burnout_s
    saw_high_mach_lock = False
    for t_val, act in zip(times, actuals, strict=True):
        if t_val < unlock_time_s - 1e-9:
            assert act == 0.0, f"Deployed before burnout+delay at t={t_val:.4f}s: {act}"
        mach_at_t = _interpolate_series(flight.mach_series, t_val)
        if mach_at_t > max_deploy_mach + 0.015:
            saw_high_mach_lock = True
            assert act == 0.0, (
                f"Deployed while Mach={mach_at_t:.3f} > {max_deploy_mach} at t={t_val:.4f}s: {act}"
            )
    assert saw_high_mach_lock

    # 2. Slew rate invariant across every consecutive telemetry sample.
    for idx in range(1, len(times)):
        dt_s = max(0.0, times[idx] - times[idx - 1])
        delta = abs(actuals[idx] - actuals[idx - 1])
        assert delta <= max_rate * dt_s + 1e-6, (
            f"Slew rate exceeded at idx={idx} (t={times[idx]:.4f}s): "
            f"|delta|={delta:.6f} > {max_rate * dt_s:.6f}"
        )


def test_air_brakes_scheduled_strategy_tracks_profile_in_real_flight() -> None:
    hardware = _default_hardware(max_rate_per_s=4.0, dead_time_s=0.0)
    control = AirBrakeControlSpec(
        enabled=True,
        sampling_rate_hz=20.0,
        time_overshoot=True,
        deploy_after_burnout_s=0.2,
        max_deploy_mach=0.95,
        min_deploy_altitude_m=0.0,
        strategy=ScheduledDeploymentStrategy(
            points=((6.0, 0.0), (8.0, 0.8), (11.0, 0.8), (13.0, 0.1))
        ),
    )
    flight = _run_isa(hardware=hardware, control=control)

    times = flight.air_brake_time_s
    actuals = flight.air_brake_actual_deployment
    assert len(times) > 50

    def _nearest_actual(target_t: float) -> float:
        idx = min(range(len(times)), key=lambda i: abs(times[i] - target_t))
        return actuals[idx]

    assert _nearest_actual(5.0) == pytest.approx(0.0, abs=1e-6)
    assert _nearest_actual(7.0) == pytest.approx(0.4, abs=0.08)
    assert _nearest_actual(9.5) == pytest.approx(0.8, abs=0.05)
    assert _nearest_actual(15.0) == pytest.approx(0.1, abs=0.05)


def test_air_brakes_golden_baseline() -> None:
    baseline = json.loads(GOLDEN_AIR_BRAKES_PATH.read_text(encoding="utf-8"))
    assert baseline["schema_version"] == 1

    inputs = baseline["inputs"]
    expected = baseline["metrics"]
    tol = baseline["tolerances"]

    hardware = AirBrakeHardwareSpec.model_validate(inputs["air_brakes_hardware"])
    control = AirBrakeControlSpec.model_validate(inputs["air_brakes_control"])
    isa = IsaAtmosphereSpec.model_validate(inputs["atmosphere"])
    launch = LaunchConfig.model_validate(inputs["launch"])

    base = build_mission_from_selection(
        rocket_id=inputs["rocket_id"],
        motor_id=inputs["motor_id"],
        site_id=inputs["site_id"],
        launch=launch,
        mission_name="air_brakes_golden_baseline",
    )
    mission = base.model_copy(
        update={
            "rocket": base.rocket.model_copy(update={"air_brakes": hardware}),
            "atmosphere": isa,
            "air_brakes_control": control,
        }
    )
    flight = run_deterministic(
        SimulationConfig(
            mission=mission,
            output_selection=OutputSelection(altitude_agl=True, mach=True, air_brakes=True),
        )
    ).flight

    assert flight.apogee_agl_m == pytest.approx(expected["apogee_agl_m"], abs=tol["apogee_agl_m"])
    assert flight.apogee_time_s == pytest.approx(
        expected["apogee_time_s"], abs=tol["apogee_time_s"]
    )
    assert flight.max_mach == pytest.approx(expected["max_mach"], abs=tol["max_mach"])
    assert flight.air_brake_max_normal_force_n == pytest.approx(
        expected["air_brake_max_normal_force_n"], abs=tol["air_brake_max_normal_force_n"]
    )
    assert len(flight.air_brake_time_s) >= int(expected["telemetry_sample_count"]) - 5


def test_air_brakes_target_apogee_closed_loop_hits_target_and_retracts_on_descent() -> None:
    target_m = 3000.0
    max_rate = 2.0
    deploy_after_burnout_s = 0.5
    max_deploy_mach = 0.85
    hardware = _default_hardware(max_rate_per_s=max_rate, dead_time_s=0.05)
    control = AirBrakeControlSpec(
        enabled=True,
        sampling_rate_hz=20.0,
        time_overshoot=True,
        deploy_after_burnout_s=deploy_after_burnout_s,
        max_deploy_mach=max_deploy_mach,
        min_deploy_altitude_m=0.0,
        strategy=TargetApogeeStrategy(
            target_apogee_m=target_m,
            kp=0.015,
            ki=0.002,
            kd=0.0,
            deadband_m=2.0,
            integral_limit=1.0,
            retract_on_descent=True,
        ),
    )
    # Run slightly past apogee so descent retraction (vz <= 0) is verified in flight.
    launch_past_apogee = LaunchConfig(
        inclination_deg=88.0,
        heading_deg=90.0,
        rail_length_m=6.0,
        terminate_on_apogee=False,
        max_time_s=40.0,
    )
    base = build_mission_from_selection(
        rocket_id="hefesto_v1",
        motor_id="medusa_knsb_a",
        site_id="irec_oper",
        launch=launch_past_apogee,
        mission_name="air_brakes_target_3000m",
    )
    mission = base.model_copy(
        update={
            "rocket": base.rocket.model_copy(update={"air_brakes": hardware}),
            "atmosphere": _ISA_ATMOSPHERE,
            "air_brakes_control": control,
        }
    )
    burnout_time_s = float(mission.rocket.motor.burn_time_s[1])
    flight = run_deterministic(
        SimulationConfig(
            mission=mission,
            output_selection=OutputSelection(altitude_agl=True, mach=True, air_brakes=True),
        )
    ).flight

    assert abs(flight.apogee_agl_m - target_m) <= 35.0, (
        f"Closed-loop apogee {flight.apogee_agl_m:.2f} m outside ±35 m of {target_m:.1f} m"
    )
    assert flight.air_brake_max_normal_force_n is not None
    assert flight.air_brake_max_normal_force_n > 0.0

    times = flight.air_brake_time_s
    actuals = flight.air_brake_actual_deployment
    unlock_time_s = burnout_time_s + deploy_after_burnout_s
    for t_val, act in zip(times, actuals, strict=True):
        if t_val < unlock_time_s - 1e-9:
            assert act == 0.0
        mach_at_t = _interpolate_series(flight.mach_series, t_val)
        if mach_at_t > max_deploy_mach + 0.015:
            assert act == 0.0
    for idx in range(1, len(times)):
        dt_s = max(0.0, times[idx] - times[idx - 1])
        assert abs(actuals[idx] - actuals[idx - 1]) <= max_rate * dt_s + 1e-6

    post_apogee = [
        act
        for t_val, act in zip(times, actuals, strict=True)
        if t_val > flight.apogee_time_s + 1.0
    ]
    assert post_apogee, "Expected telemetry samples after apogee to verify descent retraction"
    assert post_apogee[-1] == pytest.approx(0.0, abs=1e-6)


def test_air_brakes_target_apogee_unreachable_stays_retracted() -> None:
    hardware = _default_hardware()
    control = AirBrakeControlSpec(
        enabled=True,
        sampling_rate_hz=20.0,
        time_overshoot=True,
        deploy_after_burnout_s=0.5,
        max_deploy_mach=0.85,
        min_deploy_altitude_m=0.0,
        strategy=TargetApogeeStrategy(target_apogee_m=4000.0),
    )
    flight = _run_isa(hardware=hardware, control=control)
    assert flight.air_brake_actual_deployment
    assert max(flight.air_brake_actual_deployment) == 0.0
    assert flight.air_brake_max_normal_force_n == pytest.approx(0.0, abs=1e-9)


def test_output_selection_none_disables_air_brake_series_extraction() -> None:
    hardware = _default_hardware()
    control = AirBrakeControlSpec(
        enabled=True,
        deploy_after_burnout_s=0.5,
        max_deploy_mach=0.85,
        strategy=ConstantDeploymentStrategy(deployment_level=0.5),
    )
    mission = _build_isa_mission(hardware=hardware, control=control)
    flight = run_deterministic(
        SimulationConfig(mission=mission, output_selection=OutputSelection.none())
    ).flight
    assert flight.air_brake_time_s == ()
    assert flight.air_brake_commanded_deployment == ()
    assert flight.air_brake_actual_deployment == ()
    assert flight.air_brake_cd == ()
    assert flight.air_brake_max_normal_force_n is not None
    assert flight.air_brake_max_normal_force_n > 0.0


def test_air_brakes_override_rocket_drag_6dof_and_net_blade_force() -> None:
    import math

    base_mission = _build_isa_mission(hardware=None, control=None)
    rocket_ref_area = math.pi * (base_mission.rocket.radius_m**2)
    # Coupled 2D table: base Cd (~0.45) at deploy=0.0, combined Cd (+0.55) at deploy=1.0.
    coupled_table = (
        (0.0, 0.0, 0.45),
        (0.0, 0.5, 0.45),
        (0.0, 1.5, 0.55),
        (0.5, 0.0, 0.72),
        (0.5, 0.5, 0.72),
        (0.5, 1.5, 0.82),
        (1.0, 0.0, 1.00),
        (1.0, 0.5, 1.00),
        (1.0, 1.5, 1.10),
    )
    hardware = AirBrakeHardwareSpec(
        name="CoupledAirBrakes",
        reference_area_m2=rocket_ref_area,
        override_rocket_drag=True,
        drag_model=AirBrakeCsvTableDragSpec(points=coupled_table),
        actuator=AirBrakeActuatorSpec(max_rate_per_s=2.0, dead_time_s=0.0, clamp=True),
    )
    ctrl_open = AirBrakeControlSpec(
        enabled=True,
        sampling_rate_hz=20.0,
        time_overshoot=True,
        deploy_after_burnout_s=0.5,
        max_deploy_mach=0.85,
        strategy=ConstantDeploymentStrategy(deployment_level=1.0),
    )
    ctrl_closed = ctrl_open.model_copy(
        update={"strategy": ConstantDeploymentStrategy(deployment_level=0.0)}
    )

    flight_closed = _run_isa(hardware=hardware, control=ctrl_closed)
    flight_open = _run_isa(hardware=hardware, control=ctrl_open)

    assert flight_open.apogee_agl_m < flight_closed.apogee_agl_m
    assert flight_closed.air_brake_max_normal_force_n == pytest.approx(0.0, abs=1e-9)
    assert flight_open.air_brake_max_normal_force_n is not None
    assert flight_open.air_brake_max_normal_force_n > 0.0
    # Net force uses delta_cd = 0.55 (not total cd = 1.00), so it must stay below total drag bound.
    max_q = flight_open.max_dynamic_pressure_pa or 1e9
    assert flight_open.air_brake_max_normal_force_n < max_q * rocket_ref_area * 0.65


def test_air_brakes_time_overshoot_flag_reaches_rocketpy_flight(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import hefesto.adapters.rocketpy.flight_runner as runner_mod

    observed_flags: list[bool] = []
    real_flight_cls = runner_mod.Flight

    def _spy_flight(*args: object, **kwargs: object) -> object:
        observed_flags.append(bool(kwargs.get("time_overshoot")))
        return real_flight_cls(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(runner_mod, "Flight", _spy_flight)

    hardware = _default_hardware()
    control = AirBrakeControlSpec(
        enabled=True,
        sampling_rate_hz=10.0,
        time_overshoot=False,
        deploy_after_burnout_s=0.5,
        max_deploy_mach=0.85,
        strategy=ConstantDeploymentStrategy(deployment_level=0.3),
    )
    flight = _run_isa(hardware=hardware, control=control)
    assert observed_flags == [False]
    assert flight.apogee_agl_m > 0.0
    assert flight.air_brake_time_s
