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
)
from hefesto.physics import (
    DeterministicAirBrakeController,
    build_constant_air_brake_drag_table,
    compute_air_brake_normal_force_n,
    compute_analytical_air_brake_drag_table,
    evaluate_air_brake_interlocks,
    evaluate_scheduled_deployment,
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
