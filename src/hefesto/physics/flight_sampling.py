"""Pure linear interpolation of FlightResult time-series for Time Scrubber snapshots."""

from __future__ import annotations

import math
from bisect import bisect_right
from collections.abc import Sequence

from hefesto.domain import FlightInstantSnapshot, FlightResult


def _interp_xy(series: Sequence[tuple[float, float]], query_t: float) -> float | None:
    """Linearly interpolate a (t, y) sequence, clamping to endpoints; None if empty."""
    if not series:
        return None
    if len(series) == 1 or query_t <= series[0][0]:
        return float(series[0][1])
    if query_t >= series[-1][0]:
        return float(series[-1][1])
    xs = [pt[0] for pt in series]
    upper = bisect_right(xs, query_t)
    if upper <= 0:
        return float(series[0][1])
    if upper >= len(series):
        return float(series[-1][1])
    t0, y0 = series[upper - 1]
    t1, y1 = series[upper]
    if t1 <= t0:
        return float(y0)
    frac = (query_t - t0) / (t1 - t0)
    return float(y0 + (y1 - y0) * frac)


def _interp_paired(
    times: Sequence[float],
    values: Sequence[float],
    query_t: float,
) -> float | None:
    """Linearly interpolate paired (times, values) tuples, clamping to endpoints."""
    if not times or len(times) != len(values):
        return None
    if len(times) == 1 or query_t <= times[0]:
        return float(values[0])
    if query_t >= times[-1]:
        return float(values[-1])
    upper = bisect_right(times, query_t)
    if upper <= 0:
        return float(values[0])
    if upper >= len(times):
        return float(values[-1])
    t0, t1 = times[upper - 1], times[upper]
    v0, v1 = values[upper - 1], values[upper]
    if t1 <= t0:
        return float(v0)
    frac = (query_t - t0) / (t1 - t0)
    return float(v0 + (v1 - v0) * frac)


def flight_time_bounds(flight_result: FlightResult) -> tuple[float, float]:
    """Return (t_min, t_max) covered by available FlightResult time series."""
    starts: list[float] = []
    ends: list[float] = []
    for series in (
        flight_result.altitude_agl_series,
        flight_result.speed_series,
        flight_result.vertical_velocity_series,
        flight_result.mach_series,
        flight_result.acceleration_series,
    ):
        if series:
            starts.append(float(series[0][0]))
            ends.append(float(series[-1][0]))
    if flight_result.air_brake_time_s:
        starts.append(float(flight_result.air_brake_time_s[0]))
        ends.append(float(flight_result.air_brake_time_s[-1]))
    if not starts:
        return (0.0, max(0.0, float(flight_result.flight_time_s)))
    t_min = min(starts)
    t_max = max(ends)
    return (t_min, max(t_min, t_max))


def sample_flight_state_at_time(
    flight_result: FlightResult,
    time_s: float,
) -> FlightInstantSnapshot:
    """Interpolate FlightResult time-series at time_s (clamped to [t_min, t_max])."""
    if isinstance(time_s, bool) or not math.isfinite(time_s):
        raise ValueError(f"time_s must be finite, got {time_s!r}")

    t_min, t_max = flight_time_bounds(flight_result)
    clamped_t = max(t_min, min(t_max, float(time_s)))

    alt = _interp_xy(flight_result.altitude_agl_series, clamped_t)
    vz = _interp_xy(flight_result.vertical_velocity_series, clamped_t)
    speed = _interp_xy(flight_result.speed_series, clamped_t)
    mach = _interp_xy(flight_result.mach_series, clamped_t)
    accel = _interp_xy(flight_result.acceleration_series, clamped_t)

    ab_cmd = _interp_paired(
        flight_result.air_brake_time_s,
        flight_result.air_brake_commanded_deployment,
        clamped_t,
    )
    ab_act = _interp_paired(
        flight_result.air_brake_time_s,
        flight_result.air_brake_actual_deployment,
        clamped_t,
    )
    ab_cd = _interp_paired(
        flight_result.air_brake_time_s,
        flight_result.air_brake_cd,
        clamped_t,
    )

    resolved_vz = 0.0 if vz is None else vz
    resolved_speed = abs(resolved_vz) if speed is None else speed
    return FlightInstantSnapshot(
        time_s=clamped_t,
        altitude_agl_m=0.0 if alt is None else alt,
        vertical_speed_m_s=resolved_vz,
        speed_m_s=resolved_speed,
        mach=mach,
        acceleration_m_s2=accel,
        air_brake_commanded=ab_cmd,
        air_brake_actual=ab_act,
        air_brake_cd=ab_cd,
    )


__all__ = [
    "flight_time_bounds",
    "sample_flight_state_at_time",
]
