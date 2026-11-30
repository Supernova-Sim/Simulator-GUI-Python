"""Pure physics, actuator dynamics, safety interlocks, and deterministic air-brake controller."""

from __future__ import annotations

import math
from bisect import bisect_right
from collections import deque
from collections.abc import Sequence

from hefesto.domain import (
    AirBrakeActuatorSpec,
    AirBrakeAnalyticalDragSpec,
    AirBrakeConstantDragSpec,
    AirBrakeControlSpec,
    AirBrakeStepInput,
    AirBrakeStepOutput,
    ConstantDeploymentStrategy,
    ScheduledDeploymentStrategy,
    validate_air_brake_drag_table,
)

_DEAD_TIME_TOL_S = 1e-12


def _clamp_unit(value: float) -> float:
    return min(1.0, max(0.0, value))


def compute_analytical_air_brake_drag_table(
    spec: AirBrakeAnalyticalDragSpec,
    *,
    override_rocket_drag: bool = False,
) -> tuple[tuple[float, float, float], ...]:
    """Generate a finite 2D (deployment_level, mach, cd) table for a flat-plate air brake.

    When ``override_rocket_drag=False``, ``cd`` is identically ``0.0`` at
    ``deployment_level = 0.0`` and increases monotonically with deployment.
    """
    rows: list[tuple[float, float, float]] = []
    for deploy in spec.deployment_grid:
        for mach in spec.mach_grid:
            mach_scale = 1.0 + spec.compressibility_factor * (1.0 - math.exp(-2.0 * mach * mach))
            if not override_rocket_drag and math.isclose(deploy, 0.0, abs_tol=1e-12):
                cd_val = 0.0
            else:
                cd_val = spec.cd_max * deploy * mach_scale
            rows.append((float(deploy), float(mach), float(cd_val)))
    return validate_air_brake_drag_table(tuple(rows))


def build_constant_air_brake_drag_table(
    spec: AirBrakeConstantDragSpec,
    *,
    override_rocket_drag: bool = False,
) -> tuple[tuple[float, float, float], ...]:
    """Materialize a constant-Cd air-brake model as a validated 2D lookup table."""
    cd_retracted = float(spec.cd) if override_rocket_drag else 0.0
    cd_deployed = float(spec.cd)
    rows = (
        (0.0, 0.0, cd_retracted),
        (0.0, 2.0, cd_retracted),
        (1.0, 0.0, cd_deployed),
        (1.0, 2.0, cd_deployed),
    )
    return validate_air_brake_drag_table(rows)


def step_air_brake_actuator(
    current_level: float,
    target_level: float,
    dt_s: float,
    max_rate_per_s: float,
) -> float:
    """Advance actuator deployment by one step respecting slew rate and [0.0, 1.0] bounds."""
    if not all(
        math.isfinite(val) for val in (current_level, target_level, dt_s, max_rate_per_s)
    ):
        raise ValueError("Actuator inputs must all be finite")
    if dt_s < 0.0:
        raise ValueError(f"dt_s must be >= 0, got {dt_s!r}")
    if max_rate_per_s <= 0.0:
        raise ValueError(f"max_rate_per_s must be > 0, got {max_rate_per_s!r}")

    current = _clamp_unit(float(current_level))
    target = _clamp_unit(float(target_level))
    max_delta = float(max_rate_per_s) * float(dt_s)
    delta = target - current
    if abs(delta) <= max_delta:
        return target
    return _clamp_unit(current + math.copysign(max_delta, delta))


def evaluate_air_brake_interlocks(
    time_s: float,
    burnout_time_s: float,
    mach: float,
    altitude_agl_m: float,
    control_spec: AirBrakeControlSpec,
) -> bool:
    """Return True when all safety interlocks allow air-brake deployment (fail-closed)."""
    if not all(
        math.isfinite(val) for val in (time_s, burnout_time_s, mach, altitude_agl_m)
    ):
        return False
    min_deploy_time_s = burnout_time_s + control_spec.deploy_after_burnout_s
    if time_s < min_deploy_time_s:
        return False
    if mach > control_spec.max_deploy_mach:
        return False
    if altitude_agl_m < control_spec.min_deploy_altitude_m:
        return False
    return True


def evaluate_scheduled_deployment(
    time_s: float,
    points: Sequence[tuple[float, float]],
) -> float:
    """Piecewise-linear interpolation of scheduled deployment over time.

    Clamps to the first point's level for ``time_s <= points[0][0]`` and to the
    last point's level for ``time_s >= points[-1][0]``.
    """
    if not points:
        raise ValueError("Scheduled deployment points must not be empty")
    if not math.isfinite(time_s):
        raise ValueError(f"time_s must be finite, got {time_s!r}")

    if time_s <= points[0][0]:
        return _clamp_unit(float(points[0][1]))
    if time_s >= points[-1][0]:
        return _clamp_unit(float(points[-1][1]))

    times = [pt[0] for pt in points]
    upper = bisect_right(times, time_s)
    t0, y0 = points[upper - 1]
    t1, y1 = points[upper]
    if t1 <= t0:
        return _clamp_unit(float(y0))
    frac = (time_s - t0) / (t1 - t0)
    return _clamp_unit(float(y0 + (y1 - y0) * frac))


def compute_air_brake_normal_force_n(
    air_density_kg_m3: float,
    speed_m_s: float,
    reference_area_m2: float,
    cd: float,
    deployment_level: float,
) -> float:
    """Compute aerodynamic normal/drag load on the air brakes in Newtons.

    ``cd`` is the effective air-brake drag coefficient already evaluated at
    ``deployment_level`` (matching RocketPy's ``0.5 * rho * v^2 * A_ref * Cd``).
    Returns ``0.0`` whenever ``deployment_level <= 0``.
    """
    if not all(
        math.isfinite(val)
        for val in (air_density_kg_m3, speed_m_s, reference_area_m2, cd, deployment_level)
    ):
        raise ValueError("Air brake force inputs must all be finite")
    if air_density_kg_m3 < 0.0:
        raise ValueError(f"air_density_kg_m3 must be >= 0, got {air_density_kg_m3!r}")
    if reference_area_m2 <= 0.0:
        raise ValueError(f"reference_area_m2 must be > 0, got {reference_area_m2!r}")
    if cd < 0.0:
        raise ValueError(f"cd must be >= 0, got {cd!r}")

    clamped_deploy = _clamp_unit(float(deployment_level))
    if clamped_deploy <= 0.0:
        return 0.0
    dynamic_pressure_pa = 0.5 * float(air_density_kg_m3) * (float(speed_m_s) ** 2)
    return dynamic_pressure_pa * float(reference_area_m2) * float(cd)


class DeterministicAirBrakeController:
    """Per-flight stateful controller satisfying AirBrakeControllerProtocol without global state."""

    def __init__(
        self,
        control_spec: AirBrakeControlSpec,
        actuator_spec: AirBrakeActuatorSpec,
        *,
        burnout_time_s: float,
    ) -> None:
        if not math.isfinite(burnout_time_s) or burnout_time_s < 0.0:
            raise ValueError(f"burnout_time_s must be finite and >= 0, got {burnout_time_s!r}")
        self._control_spec = control_spec
        self._actuator_spec = actuator_spec
        self._burnout_time_s = float(burnout_time_s)
        self._command_history: deque[tuple[float, float]] = deque()

    def _evaluate_strategy(self, time_s: float) -> float:
        strategy = self._control_spec.strategy
        if isinstance(strategy, ConstantDeploymentStrategy):
            return float(strategy.deployment_level)
        if isinstance(strategy, ScheduledDeploymentStrategy):
            return evaluate_scheduled_deployment(time_s, strategy.points)
        raise ValueError(f"Unsupported air-brake strategy: {strategy!r}")

    def _resolve_delayed_target(self, time_s: float, commanded: float) -> float:
        dead_time_s = self._actuator_spec.dead_time_s
        if dead_time_s <= 0.0:
            return commanded

        self._command_history.append((time_s, commanded))
        effective_time_s = time_s - dead_time_s + _DEAD_TIME_TOL_S

        delayed_target = 0.0
        matched_count = 0
        for sample_time_s, sample_cmd in self._command_history:
            if sample_time_s <= effective_time_s:
                delayed_target = sample_cmd
                matched_count += 1
            else:
                break

        # Keep only the latest matured command so history stays bounded by the dead-time window.
        for _ in range(max(0, matched_count - 1)):
            self._command_history.popleft()
        return delayed_target

    def step(self, step_input: AirBrakeStepInput) -> AirBrakeStepOutput:
        """Advance control, dead time, interlocks, and slew-rate actuator by one step."""
        safe_to_deploy = evaluate_air_brake_interlocks(
            time_s=step_input.time_s,
            burnout_time_s=self._burnout_time_s,
            mach=step_input.mach,
            altitude_agl_m=step_input.altitude_agl_m,
            control_spec=self._control_spec,
        )
        interlock_active = not safe_to_deploy

        if not self._control_spec.enabled or interlock_active:
            commanded = 0.0
        else:
            commanded = _clamp_unit(self._evaluate_strategy(step_input.time_s))

        actuator_target = self._resolve_delayed_target(step_input.time_s, commanded)
        if interlock_active:
            actuator_target = 0.0

        actual = step_air_brake_actuator(
            current_level=step_input.current_deployment,
            target_level=actuator_target,
            dt_s=step_input.dt_s,
            max_rate_per_s=self._actuator_spec.max_rate_per_s,
        )
        return AirBrakeStepOutput(
            commanded_deployment=commanded,
            actual_deployment=actual,
            interlock_active=interlock_active,
        )


__all__ = [
    "DeterministicAirBrakeController",
    "build_constant_air_brake_drag_table",
    "compute_air_brake_normal_force_n",
    "compute_analytical_air_brake_drag_table",
    "evaluate_air_brake_interlocks",
    "evaluate_scheduled_deployment",
    "step_air_brake_actuator",
]
