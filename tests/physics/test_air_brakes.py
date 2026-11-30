"""Unit tests for pure air-brake physics, actuator dynamics, interlocks, and controller."""

from __future__ import annotations

import math

import pytest

from hefesto.domain import (
    AirBrakeActuatorSpec,
    AirBrakeAnalyticalDragSpec,
    AirBrakeConstantDragSpec,
    AirBrakeControllerProtocol,
    AirBrakeControlSpec,
    AirBrakeStepInput,
    ConstantDeploymentStrategy,
    ScheduledDeploymentStrategy,
    TargetApogeeStrategy,
)
from hefesto.physics import (
    STANDARD_GRAVITY_M_S2,
    DeterministicAirBrakeController,
    build_constant_air_brake_drag_table,
    compute_air_brake_normal_force_n,
    compute_analytical_air_brake_drag_table,
    evaluate_air_brake_interlocks,
    evaluate_scheduled_deployment,
    interpolate_air_brake_base_cd,
    predict_ballistic_apogee_agl_m,
    step_air_brake_actuator,
)


def test_analytical_air_brake_drag_table_zero_retracted_and_monotonic() -> None:
    spec = AirBrakeAnalyticalDragSpec(
        cd_max=1.28,
        compressibility_factor=0.2,
        deployment_grid=(0.0, 0.25, 0.5, 0.75, 1.0),
        mach_grid=(0.0, 0.4, 0.8, 1.2),
    )
    table = compute_analytical_air_brake_drag_table(spec, override_rocket_drag=False)
    assert len(table) == len(spec.deployment_grid) * len(spec.mach_grid)
    assert all(math.isfinite(d) and math.isfinite(m) and math.isfinite(c) for d, m, c in table)

    by_mach: dict[float, list[tuple[float, float]]] = {}
    for deploy, mach, cd in table:
        if deploy == 0.0:
            assert cd == 0.0
        by_mach.setdefault(mach, []).append((deploy, cd))

    for mach, samples in by_mach.items():
        samples.sort(key=lambda item: item[0])
        cds = [cd for _, cd in samples]
        assert all(cds[idx] < cds[idx + 1] for idx in range(len(cds) - 1)), (
            f"Expected strictly monotonic Cd vs deployment at Mach={mach}: {samples}"
        )


def test_constant_air_brake_drag_table_override_flag() -> None:
    spec = AirBrakeConstantDragSpec(cd=1.15)
    additive = build_constant_air_brake_drag_table(spec, override_rocket_drag=False)
    override = build_constant_air_brake_drag_table(spec, override_rocket_drag=True)

    assert all(cd == 0.0 for deploy, _, cd in additive if deploy == 0.0)
    assert all(cd == pytest.approx(1.15) for deploy, _, cd in additive if deploy == 1.0)
    assert all(cd == pytest.approx(1.15) for _, _, cd in override)


def test_step_air_brake_actuator_slew_rate_and_clamping() -> None:
    # Slew rate limited upward and downward.
    assert step_air_brake_actuator(0.0, 1.0, 0.1, 2.0) == pytest.approx(0.2)
    assert step_air_brake_actuator(0.8, 0.0, 0.1, 2.0) == pytest.approx(0.6)
    # Reaches exact target when within max_rate * dt.
    assert step_air_brake_actuator(0.95, 1.0, 0.1, 2.0) == pytest.approx(1.0)
    assert step_air_brake_actuator(0.1, 0.0, 0.1, 2.0) == pytest.approx(0.0)
    # Zero dt leaves deployment unchanged.
    assert step_air_brake_actuator(0.4, 1.0, 0.0, 2.0) == pytest.approx(0.4)
    # Out-of-range inputs are clamped to [0, 1].
    assert step_air_brake_actuator(-0.5, 1.5, 1.0, 10.0) == pytest.approx(1.0)
    assert step_air_brake_actuator(1.5, -0.5, 1.0, 10.0) == pytest.approx(0.0)

    with pytest.raises(ValueError):
        step_air_brake_actuator(0.0, 1.0, -0.01, 2.0)
    with pytest.raises(ValueError):
        step_air_brake_actuator(0.0, 1.0, 0.1, 0.0)
    with pytest.raises(ValueError):
        step_air_brake_actuator(math.nan, 1.0, 0.1, 2.0)


def test_evaluate_air_brake_interlocks_exact_boundaries() -> None:
    control = AirBrakeControlSpec(
        enabled=True,
        deploy_after_burnout_s=0.5,
        max_deploy_mach=0.80,
        min_deploy_altitude_m=150.0,
    )
    burnout_s = 3.0

    # Exact safe boundary passes.
    assert evaluate_air_brake_interlocks(3.5, burnout_s, 0.80, 150.0, control) is True

    # Each interlock individually blocks just beyond the boundary.
    assert evaluate_air_brake_interlocks(3.4999, burnout_s, 0.50, 500.0, control) is False
    assert evaluate_air_brake_interlocks(4.0, burnout_s, 0.8001, 500.0, control) is False
    assert evaluate_air_brake_interlocks(4.0, burnout_s, 0.50, 149.999, control) is False

    # Fail-closed on non-finite values.
    assert evaluate_air_brake_interlocks(math.nan, burnout_s, 0.5, 500.0, control) is False
    assert evaluate_air_brake_interlocks(4.0, burnout_s, math.inf, 500.0, control) is False


def test_evaluate_scheduled_deployment_linear_and_boundaries() -> None:
    points = ((4.0, 0.0), (6.0, 1.0), (10.0, 0.2))
    assert evaluate_scheduled_deployment(0.0, points) == pytest.approx(0.0)
    assert evaluate_scheduled_deployment(4.0, points) == pytest.approx(0.0)
    assert evaluate_scheduled_deployment(5.0, points) == pytest.approx(0.5)
    assert evaluate_scheduled_deployment(6.0, points) == pytest.approx(1.0)
    assert evaluate_scheduled_deployment(8.0, points) == pytest.approx(0.6)
    assert evaluate_scheduled_deployment(15.0, points) == pytest.approx(0.2)

    assert evaluate_scheduled_deployment(1.0, ((5.0, 0.4),)) == pytest.approx(0.4)
    assert evaluate_scheduled_deployment(9.0, ((5.0, 0.4),)) == pytest.approx(0.4)


def test_compute_air_brake_normal_force_n() -> None:
    assert compute_air_brake_normal_force_n(1.225, 200.0, 0.01, 1.28, 0.0) == 0.0
    expected = 0.5 * 1.225 * (200.0**2) * 0.01 * 0.64
    assert compute_air_brake_normal_force_n(1.225, 200.0, 0.01, 0.64, 0.5) == pytest.approx(
        expected
    )
    with pytest.raises(ValueError):
        compute_air_brake_normal_force_n(-1.0, 100.0, 0.01, 1.0, 1.0)
    with pytest.raises(ValueError):
        compute_air_brake_normal_force_n(1.225, 100.0, 0.0, 1.0, 1.0)


def test_deterministic_controller_dead_time_interlocks_and_isolation() -> None:
    control = AirBrakeControlSpec(
        enabled=True,
        deploy_after_burnout_s=0.0,
        max_deploy_mach=0.85,
        min_deploy_altitude_m=0.0,
        strategy=ConstantDeploymentStrategy(deployment_level=1.0),
    )
    actuator = AirBrakeActuatorSpec(max_rate_per_s=2.0, dead_time_s=0.2, clamp=True)
    controller_a = DeterministicAirBrakeController(control, actuator, burnout_time_s=0.0)
    controller_b = DeterministicAirBrakeController(control, actuator, burnout_time_s=0.0)
    assert isinstance(controller_a, AirBrakeControllerProtocol)

    dt_s = 0.1
    actual = 0.0
    outputs = []
    for step_idx in range(6):
        time_s = step_idx * dt_s
        out = controller_a.step(
            AirBrakeStepInput(
                time_s=time_s,
                dt_s=dt_s,
                altitude_agl_m=200.0,
                speed_m_s=150.0,
                mach=0.45,
                current_deployment=actual,
            )
        )
        outputs.append(out)
        actual = out.actual_deployment

    # t=0.0 and t=0.1 are within dead_time_s=0.2 -> actual remains 0.0 despite commanded=1.0.
    assert outputs[0].commanded_deployment == pytest.approx(1.0)
    assert outputs[0].actual_deployment == pytest.approx(0.0)
    assert outputs[1].actual_deployment == pytest.approx(0.0)
    # t=0.2: command from t=0.0 matures -> slews by max_rate * dt = 0.2 per step.
    assert outputs[2].actual_deployment == pytest.approx(0.2)
    assert outputs[3].actual_deployment == pytest.approx(0.4)
    assert outputs[4].actual_deployment == pytest.approx(0.6)
    assert outputs[5].actual_deployment == pytest.approx(0.8)

    # Second controller instance must have completely independent history.
    fresh = controller_b.step(
        AirBrakeStepInput(
            time_s=0.0,
            dt_s=0.1,
            altitude_agl_m=200.0,
            speed_m_s=150.0,
            mach=0.45,
            current_deployment=0.0,
        )
    )
    assert fresh.actual_deployment == pytest.approx(0.0)


def test_deterministic_controller_scheduled_strategy() -> None:
    control = AirBrakeControlSpec(
        enabled=True,
        deploy_after_burnout_s=0.0,
        max_deploy_mach=1.0,
        min_deploy_altitude_m=0.0,
        strategy=ScheduledDeploymentStrategy(points=((1.0, 0.0), (2.0, 0.8), (3.0, 0.2))),
    )
    actuator = AirBrakeActuatorSpec(max_rate_per_s=10.0, dead_time_s=0.0)
    controller = DeterministicAirBrakeController(control, actuator, burnout_time_s=0.5)

    out_mid = controller.step(
        AirBrakeStepInput(
            time_s=1.5,
            dt_s=0.1,
            altitude_agl_m=300.0,
            speed_m_s=100.0,
            mach=0.3,
            current_deployment=0.0,
        )
    )
    assert out_mid.interlock_active is False
    assert out_mid.commanded_deployment == pytest.approx(0.4)
    assert out_mid.actual_deployment == pytest.approx(0.4)


def test_compute_air_brake_normal_force_override_vs_additive() -> None:
    q = 0.5 * 1.225 * (180.0**2)
    area = 0.02

    # Additive mode (override_rocket_drag=False): uses cd directly.
    f_add = compute_air_brake_normal_force_n(
        1.225, 180.0, area, 0.90, 0.5, override_rocket_drag=False, base_cd=0.45
    )
    assert f_add == pytest.approx(q * area * 0.90)

    # Override mode (override_rocket_drag=True): subtracts base_cd clamped at 0.
    f_ovr = compute_air_brake_normal_force_n(
        1.225, 180.0, area, 0.90, 0.5, override_rocket_drag=True, base_cd=0.45
    )
    assert f_ovr == pytest.approx(q * area * 0.45)

    # When cd_total < base_cd, delta_cd clamps to 0.0.
    f_clamped = compute_air_brake_normal_force_n(
        1.225, 180.0, area, 0.40, 0.5, override_rocket_drag=True, base_cd=0.45
    )
    assert f_clamped == 0.0

    # Interpolator extracts baseline deployment=0.0 slice accurately.
    table = (
        (0.0, 0.0, 0.40),
        (0.0, 1.0, 0.60),
        (1.0, 0.0, 1.20),
        (1.0, 1.0, 1.50),
    )
    assert interpolate_air_brake_base_cd(table, 0.5) == pytest.approx(0.50)


def test_predict_ballistic_apogee_agl_m_physics_invariants() -> None:
    # Descent or zero vertical speed returns current altitude immediately.
    assert (
        predict_ballistic_apogee_agl_m(
            altitude_agl_m=1200.0,
            vertical_speed_m_s=0.0,
            speed_m_s=15.0,
            air_density_kg_m3=1.0,
            dry_mass_kg=20.0,
            rocket_reference_area_m2=0.02,
            base_cd=0.5,
        )
        == 1200.0
    )
    assert (
        predict_ballistic_apogee_agl_m(
            altitude_agl_m=1200.0,
            vertical_speed_m_s=-25.0,
            speed_m_s=25.0,
            air_density_kg_m3=1.0,
            dry_mass_kg=20.0,
            rocket_reference_area_m2=0.02,
            base_cd=0.5,
        )
        == 1200.0
    )

    # Zero drag reproduces exact vacuum ballistic apogee h + vz^2 / (2g).
    vz = 200.0
    expected_vacuum = 500.0 + (vz * vz) / (2.0 * STANDARD_GRAVITY_M_S2)
    vacuum_pred = predict_ballistic_apogee_agl_m(
        altitude_agl_m=500.0,
        vertical_speed_m_s=vz,
        speed_m_s=vz,
        air_density_kg_m3=1.225,
        dry_mass_kg=20.0,
        rocket_reference_area_m2=0.02,
        base_cd=0.0,
    )
    assert vacuum_pred == pytest.approx(expected_vacuum, rel=1e-12)

    # Positive drag predicts apogee strictly lower than vacuum apogee.
    drag_pred = predict_ballistic_apogee_agl_m(
        altitude_agl_m=500.0,
        vertical_speed_m_s=vz,
        speed_m_s=vz,
        air_density_kg_m3=1.225,
        dry_mass_kg=20.0,
        rocket_reference_area_m2=0.02,
        base_cd=0.5,
    )
    assert 500.0 < drag_pred < expected_vacuum


def test_target_apogee_controller_response_deadband_anti_windup_and_retract() -> None:
    control = AirBrakeControlSpec(
        enabled=True,
        deploy_after_burnout_s=0.0,
        max_deploy_mach=0.95,
        min_deploy_altitude_m=0.0,
        strategy=TargetApogeeStrategy(
            target_apogee_m=1000.0,
            kp=0.01,
            ki=0.02,
            kd=0.0,
            deadband_m=5.0,
            integral_limit=0.5,
            retract_on_descent=True,
        ),
    )
    actuator = AirBrakeActuatorSpec(max_rate_per_s=2.0, dead_time_s=0.0)
    ctrl = DeterministicAirBrakeController(
        control,
        actuator,
        burnout_time_s=0.0,
        dry_mass_kg=20.0,
        rocket_reference_area_m2=0.02,
        base_cd_curve=((0.0, 0.0), (1.0, 0.0)),  # Zero drag for exact predictable apogee.
    )

    # 1. Predicted apogee > target (800 + 100^2/(2g) ~= 1310 m > 1000 m) -> opens (slew-limited).
    out_open = ctrl.step(
        AirBrakeStepInput(
            time_s=1.0,
            dt_s=0.1,
            altitude_agl_m=800.0,
            speed_m_s=100.0,
            mach=0.3,
            current_deployment=0.0,
            vertical_speed_m_s=100.0,
            air_density_kg_m3=1.225,
        )
    )
    assert out_open.commanded_deployment == pytest.approx(1.0)
    assert out_open.actual_deployment == pytest.approx(0.2)
    # Anti-windup: saturated high with positive error must NOT grow integral.
    assert ctrl._integral_error == pytest.approx(0.0)

    # 2. Inside deadband (|predicted - 1000| <= 5 m): holds previous command (1.0).
    vz_on_target = math.sqrt(2.0 * STANDARD_GRAVITY_M_S2 * 200.0)  # 800 + 200 = 1000 m
    out_dead = ctrl.step(
        AirBrakeStepInput(
            time_s=1.1,
            dt_s=0.1,
            altitude_agl_m=800.0,
            speed_m_s=vz_on_target,
            mach=0.2,
            current_deployment=out_open.actual_deployment,
            vertical_speed_m_s=vz_on_target,
            air_density_kg_m3=1.225,
        )
    )
    assert out_dead.commanded_deployment == pytest.approx(1.0)

    # 3. Predicted apogee < target (800 + 20^2/(2g) ~= 820 m < 1000 m) -> closes.
    out_close = ctrl.step(
        AirBrakeStepInput(
            time_s=1.2,
            dt_s=0.1,
            altitude_agl_m=800.0,
            speed_m_s=20.0,
            mach=0.06,
            current_deployment=out_dead.actual_deployment,
            vertical_speed_m_s=20.0,
            air_density_kg_m3=1.225,
        )
    )
    assert out_close.commanded_deployment == pytest.approx(0.0)
    assert out_close.actual_deployment < out_dead.actual_deployment

    # 4. Descent (vz <= 0) with retract_on_descent=True -> commands 0.0.
    out_desc = ctrl.step(
        AirBrakeStepInput(
            time_s=1.3,
            dt_s=0.5,
            altitude_agl_m=1200.0,
            speed_m_s=10.0,
            mach=0.03,
            current_deployment=0.5,
            vertical_speed_m_s=-10.0,
            air_density_kg_m3=1.225,
        )
    )
    assert out_desc.commanded_deployment == 0.0
    assert out_desc.actual_deployment == 0.0


@pytest.mark.parametrize(
    ("t_query", "expected"),
    [
        (-5.0, 0.1),
        (0.0, 0.1),
        (2.0, 0.1),
        (4.0, 0.5),
        (6.0, 0.9),
        (10.0, 0.3),
        (99.0, 0.3),
    ],
)
def test_scheduled_deployment_boundaries_and_exact_nodes(t_query: float, expected: float) -> None:
    points = ((2.0, 0.1), (6.0, 0.9), (10.0, 0.3))
    assert evaluate_scheduled_deployment(t_query, points) == pytest.approx(expected)


@pytest.mark.parametrize(
    "bad_points",
    [
        ((2.0, 0.1), (2.0, 0.5)),  # duplicate time
        ((5.0, 0.1), (3.0, 0.5)),  # decreasing time
    ],
)
def test_scheduled_strategy_rejects_duplicate_or_decreasing_times(
    bad_points: tuple[tuple[float, float], ...],
) -> None:
    with pytest.raises(ValueError, match="strictly increase"):
        ScheduledDeploymentStrategy(points=bad_points)


def test_target_apogee_adverse_dead_time_pid_anti_windup_and_descent_modes() -> None:
    # 1. Prolonged saturation with ki > 0 + dead_time_s > 0 + PID (kd > 0) + deadband=0.0.
    control = AirBrakeControlSpec(
        enabled=True,
        deploy_after_burnout_s=0.0,
        max_deploy_mach=0.95,
        min_deploy_altitude_m=0.0,
        strategy=TargetApogeeStrategy(
            target_apogee_m=1000.0,
            kp=0.01,
            ki=0.05,
            kd=0.002,
            deadband_m=0.0,
            integral_limit=1.0,
            retract_on_descent=False,
        ),
    )
    actuator = AirBrakeActuatorSpec(max_rate_per_s=5.0, dead_time_s=0.15, clamp=True)
    ctrl = DeterministicAirBrakeController(
        control,
        actuator,
        burnout_time_s=0.0,
        dry_mass_kg=20.0,
        rocket_reference_area_m2=0.02,
        base_cd_curve=((0.0, 0.0), (1.0, 0.0)),
    )

    # Prolonged high error (~500 m overshoot) for 20 steps: integral must NOT wind up.
    actual = 0.0
    t = 0.0
    for idx in range(20):
        dt = 0.05 if idx % 2 == 0 else 0.025  # variable dt_s
        out = ctrl.step(
            AirBrakeStepInput(
                time_s=t,
                dt_s=dt,
                altitude_agl_m=1000.0,
                speed_m_s=100.0,
                mach=0.3,
                current_deployment=actual,
                vertical_speed_m_s=100.0,
                air_density_kg_m3=1.225,
            )
        )
        if t < 0.15 - 1e-9:
            assert out.actual_deployment == pytest.approx(0.0)
        actual = out.actual_deployment
        t += dt
    assert actual > 0.5
    assert ctrl._integral_error == pytest.approx(0.0)

    # Error flips negative (-50 m): without windup, command drops immediately to 0.0.
    out_flip = ctrl.step(
        AirBrakeStepInput(
            time_s=t,
            dt_s=1e-6,  # tiny dt_s must remain finite
            altitude_agl_m=950.0,
            speed_m_s=0.0,
            mach=0.01,
            current_deployment=actual,
            vertical_speed_m_s=0.0,
            air_density_kg_m3=1.225,
        )
    )
    assert math.isfinite(out_flip.commanded_deployment)
    assert out_flip.commanded_deployment == pytest.approx(0.0)

    # Zero dt_s also stays finite and safe.
    out_zero_dt = ctrl.step(
        AirBrakeStepInput(
            time_s=t,
            dt_s=0.0,
            altitude_agl_m=1200.0,
            speed_m_s=10.0,
            mach=0.03,
            current_deployment=actual,
            vertical_speed_m_s=-10.0,
            air_density_kg_m3=1.225,
        )
    )
    # retract_on_descent=False with alt=1200 > target=1000 keeps commanding deployment > 0.
    assert out_zero_dt.commanded_deployment > 0.0
    assert math.isfinite(out_zero_dt.actual_deployment)
