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
    TargetApogeeStrategy,
    validate_air_brake_drag_table,
)
from hefesto.physics.constants import STANDARD_GRAVITY_M_S2

_DEAD_TIME_TOL_S = 1e-12
_BALLISTIC_PREDICTOR_STEPS = 16
_DEFAULT_SCALE_HEIGHT_M = 8500.0
_DEFAULT_BASE_CD = 0.5


def _clamp_unit(value: float) -> float:
    return min(1.0, max(0.0, value))


def _interpolate_xy_clamped(points: Sequence[tuple[float, float]], x_query: float) -> float:
    if not points:
        raise ValueError("Interpolation curve must not be empty")
    if x_query <= points[0][0]:
        return float(points[0][1])
    if x_query >= points[-1][0]:
        return float(points[-1][1])
    xs = [pt[0] for pt in points]
    upper = bisect_right(xs, x_query)
    x0, y0 = points[upper - 1]
    x1, y1 = points[upper]
    if x1 <= x0:
        return float(y0)
    frac = (x_query - x0) / (x1 - x0)
    return float(y0 + (y1 - y0) * frac)


def interpolate_air_brake_base_cd(
    drag_table: Sequence[tuple[float, float, float]],
    mach: float,
) -> float:
    """Interpolate baseline Cd(deployment=0.0, mach) from a 2D air-brake drag table."""
    if not math.isfinite(mach) or mach < 0.0:
        raise ValueError(f"mach must be finite and >= 0, got {mach!r}")
    base_slice = sorted(
        (float(m_val), float(cd_val))
        for deploy, m_val, cd_val in drag_table
        if math.isclose(deploy, 0.0, abs_tol=1e-9)
    )
    if not base_slice:
        return 0.0
    return max(0.0, _interpolate_xy_clamped(base_slice, float(mach)))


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
    *,
    override_rocket_drag: bool = False,
    base_cd: float = 0.0,
) -> float:
    """Compute aerodynamic normal/drag load on the air-brake blades in Newtons.

    When ``override_rocket_drag=False``, ``cd`` is the incremental air-brake drag
    coefficient already evaluated at ``deployment_level``.
    When ``override_rocket_drag=True``, ``cd`` is the combined vehicle + air-brake
    drag coefficient and the blade load uses ``max(0.0, cd - base_cd)``.
    Returns ``0.0`` whenever ``deployment_level <= 0``.
    """
    if not all(
        math.isfinite(val)
        for val in (
            air_density_kg_m3,
            speed_m_s,
            reference_area_m2,
            cd,
            deployment_level,
            base_cd,
        )
    ):
        raise ValueError("Air brake force inputs must all be finite")
    if air_density_kg_m3 < 0.0:
        raise ValueError(f"air_density_kg_m3 must be >= 0, got {air_density_kg_m3!r}")
    if reference_area_m2 <= 0.0:
        raise ValueError(f"reference_area_m2 must be > 0, got {reference_area_m2!r}")
    if cd < 0.0:
        raise ValueError(f"cd must be >= 0, got {cd!r}")
    if base_cd < 0.0:
        raise ValueError(f"base_cd must be >= 0, got {base_cd!r}")

    clamped_deploy = _clamp_unit(float(deployment_level))
    if clamped_deploy <= 0.0:
        return 0.0
    effective_cd = max(0.0, float(cd) - float(base_cd)) if override_rocket_drag else float(cd)
    dynamic_pressure_pa = 0.5 * float(air_density_kg_m3) * (float(speed_m_s) ** 2)
    return dynamic_pressure_pa * float(reference_area_m2) * effective_cd


def predict_ballistic_apogee_agl_m(
    *,
    altitude_agl_m: float,
    vertical_speed_m_s: float,
    speed_m_s: float,
    air_density_kg_m3: float,
    dry_mass_kg: float,
    rocket_reference_area_m2: float,
    base_cd: float,
    gravity_m_s2: float = STANDARD_GRAVITY_M_S2,
    scale_height_m: float = _DEFAULT_SCALE_HEIGHT_M,
) -> float:
    """Predict remaining ballistic apogee AGL using constant-cost 1D vertical integration.

    Integrates ``dh / dvz = vz / (g + k(h) * v * vz)`` over 16 midpoint steps from
    ``vertical_speed_m_s`` down to ``0`` with exponential density decay ``exp(-dh / H)``.
    Returns ``altitude_agl_m`` immediately when ``vertical_speed_m_s <= 0`` and reduces
    identically to ``h + vz^2 / (2g)`` when aerodynamic drag is zero.
    """
    inputs = (
        altitude_agl_m,
        vertical_speed_m_s,
        speed_m_s,
        air_density_kg_m3,
        dry_mass_kg,
        rocket_reference_area_m2,
        base_cd,
        gravity_m_s2,
        scale_height_m,
    )
    if not all(math.isfinite(val) for val in inputs):
        raise ValueError("Ballistic apogee predictor inputs must all be finite")
    if air_density_kg_m3 < 0.0:
        raise ValueError(f"air_density_kg_m3 must be >= 0, got {air_density_kg_m3!r}")
    if dry_mass_kg <= 0.0:
        raise ValueError(f"dry_mass_kg must be > 0, got {dry_mass_kg!r}")
    if rocket_reference_area_m2 <= 0.0:
        raise ValueError(
            f"rocket_reference_area_m2 must be > 0, got {rocket_reference_area_m2!r}"
        )
    if base_cd < 0.0:
        raise ValueError(f"base_cd must be >= 0, got {base_cd!r}")
    if gravity_m_s2 <= 0.0:
        raise ValueError(f"gravity_m_s2 must be > 0, got {gravity_m_s2!r}")
    if scale_height_m <= 0.0:
        raise ValueError(f"scale_height_m must be > 0, got {scale_height_m!r}")

    alt_m = float(altitude_agl_m)
    vz = float(vertical_speed_m_s)
    if vz <= 0.0:
        return alt_m

    g = float(gravity_m_s2)
    rho = float(air_density_kg_m3)
    cd = float(base_cd)
    if rho == 0.0 or cd == 0.0:
        return alt_m + (vz * vz) / (2.0 * g)

    speed = max(abs(float(speed_m_s)), vz)
    vh = math.sqrt(max(0.0, speed * speed - vz * vz))
    k0 = 0.5 * rho * cd * float(rocket_reference_area_m2) / float(dry_mass_kg)
    dv = vz / _BALLISTIC_PREDICTOR_STEPS
    dh = 0.0
    for idx in range(_BALLISTIC_PREDICTOR_STEPS):
        v_mid = vz - (idx + 0.5) * dv
        v_total = math.hypot(v_mid, vh) if vh > 0.0 else v_mid
        rho_scale = math.exp(-dh / float(scale_height_m))
        decel = g + k0 * rho_scale * v_total * v_mid
        dh += (v_mid / decel) * dv
    return alt_m + dh


class DeterministicAirBrakeController:
    """Per-flight stateful controller satisfying AirBrakeControllerProtocol without global state."""

    def __init__(
        self,
        control_spec: AirBrakeControlSpec,
        actuator_spec: AirBrakeActuatorSpec,
        *,
        burnout_time_s: float,
        dry_mass_kg: float | None = None,
        rocket_reference_area_m2: float | None = None,
        base_cd_curve: Sequence[tuple[float, float]] = (),
    ) -> None:
        if not math.isfinite(burnout_time_s) or burnout_time_s < 0.0:
            raise ValueError(f"burnout_time_s must be finite and >= 0, got {burnout_time_s!r}")
        if isinstance(control_spec.strategy, TargetApogeeStrategy):
            if dry_mass_kg is None or not math.isfinite(dry_mass_kg) or dry_mass_kg <= 0.0:
                raise ValueError(
                    "TargetApogeeStrategy requires finite dry_mass_kg > 0"
                )
            if (
                rocket_reference_area_m2 is None
                or not math.isfinite(rocket_reference_area_m2)
                or rocket_reference_area_m2 <= 0.0
            ):
                raise ValueError(
                    "TargetApogeeStrategy requires finite rocket_reference_area_m2 > 0"
                )
        self._control_spec = control_spec
        self._actuator_spec = actuator_spec
        self._burnout_time_s = float(burnout_time_s)
        self._dry_mass_kg = float(dry_mass_kg) if dry_mass_kg is not None else None
        self._rocket_reference_area_m2 = (
            float(rocket_reference_area_m2) if rocket_reference_area_m2 is not None else None
        )
        self._base_cd_curve = tuple(
            (float(mach_pt), float(cd_pt)) for mach_pt, cd_pt in base_cd_curve
        )
        self._command_history: deque[tuple[float, float]] = deque()
        self._integral_error: float = 0.0
        self._prev_error_m: float | None = None
        self._last_command: float = 0.0

    def _base_cd_at_mach(self, mach: float) -> float:
        if not self._base_cd_curve:
            return _DEFAULT_BASE_CD
        return max(0.0, _interpolate_xy_clamped(self._base_cd_curve, float(mach)))

    def _evaluate_target_apogee(
        self,
        strategy: TargetApogeeStrategy,
        step_input: AirBrakeStepInput,
    ) -> float:
        if strategy.retract_on_descent and step_input.vertical_speed_m_s <= 0.0:
            self._prev_error_m = None
            self._last_command = 0.0
            return 0.0

        assert self._dry_mass_kg is not None
        assert self._rocket_reference_area_m2 is not None
        predicted_apogee_m = predict_ballistic_apogee_agl_m(
            altitude_agl_m=step_input.altitude_agl_m,
            vertical_speed_m_s=step_input.vertical_speed_m_s,
            speed_m_s=step_input.speed_m_s,
            air_density_kg_m3=step_input.air_density_kg_m3,
            dry_mass_kg=self._dry_mass_kg,
            rocket_reference_area_m2=self._rocket_reference_area_m2,
            base_cd=self._base_cd_at_mach(step_input.mach),
        )
        error_m = predicted_apogee_m - float(strategy.target_apogee_m)

        if abs(error_m) <= float(strategy.deadband_m):
            self._prev_error_m = error_m
            return self._last_command

        derivative = (
            (error_m - self._prev_error_m) / float(step_input.dt_s)
            if self._prev_error_m is not None and step_input.dt_s > 0.0
            else 0.0
        )
        raw_pre_int = (
            float(strategy.kp) * error_m
            + float(strategy.ki) * self._integral_error
            + float(strategy.kd) * derivative
        )
        # Conditional integration anti-windup: freeze integral when saturated in error direction.
        saturated_high = raw_pre_int >= 1.0 and error_m > 0.0
        saturated_low = raw_pre_int <= 0.0 and error_m < 0.0
        if (
            strategy.ki > 0.0
            and strategy.integral_limit > 0.0
            and step_input.dt_s > 0.0
            and not (saturated_high or saturated_low)
        ):
            updated_integral = self._integral_error + error_m * float(step_input.dt_s)
            limit = float(strategy.integral_limit)
            self._integral_error = max(-limit, min(limit, updated_integral))

        raw_output = (
            float(strategy.kp) * error_m
            + float(strategy.ki) * self._integral_error
            + float(strategy.kd) * derivative
        )
        command = _clamp_unit(raw_output)
        self._prev_error_m = error_m
        self._last_command = command
        return command

    def _evaluate_strategy(self, step_input: AirBrakeStepInput) -> float:
        strategy = self._control_spec.strategy
        if isinstance(strategy, ConstantDeploymentStrategy):
            return float(strategy.deployment_level)
        if isinstance(strategy, ScheduledDeploymentStrategy):
            return evaluate_scheduled_deployment(step_input.time_s, strategy.points)
        if isinstance(strategy, TargetApogeeStrategy):
            return self._evaluate_target_apogee(strategy, step_input)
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
            self._prev_error_m = None
            self._last_command = 0.0
        else:
            commanded = _clamp_unit(self._evaluate_strategy(step_input))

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
    "interpolate_air_brake_base_cd",
    "predict_ballistic_apogee_agl_m",
    "step_air_brake_actuator",
]
