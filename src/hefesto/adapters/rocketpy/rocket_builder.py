"""RocketPy Rocket assembly in nose_to_tail coordinates from a PreparedRocketBuild DTO."""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Final

from rocketpy import Function, Rocket, SolidMotor

from hefesto.adapters.rocketpy.air_brakes_builder import attach_air_brakes
from hefesto.adapters.rocketpy.motor_builder import build_solid_motor
from hefesto.domain import (
    AirBrakeControllerProtocol,
    FinGeometryMode,
    FinSetSpec,
    GeometryValidationError,
    PreparedRocketBuild,
)

_ROCKET_COORDINATE_SYSTEM: Final[str] = "nose_to_tail"


def _require_positive_finite(value: float, name: str) -> float:
    if isinstance(value, bool) or not math.isfinite(value) or value <= 0.0:
        raise ValueError(f"{name} must be finite and > 0, got {value!r}")
    return float(value)


def _polygon_area_m2(points_m: Sequence[tuple[float, float]]) -> float:
    if len(points_m) < 3:
        raise GeometryValidationError(f"Fin polygon requires >= 3 vertices, got {len(points_m)}")
    twice_area = 0.0
    count = len(points_m)
    for idx in range(count):
        x1, y1 = points_m[idx]
        x2, y2 = points_m[(idx + 1) % count]
        twice_area += x1 * y2 - x2 * y1
    area = abs(twice_area) / 2.0
    if math.isclose(area, 0.0, abs_tol=1e-15):
        raise GeometryValidationError("Fin polygon has zero area")
    return area


def _to_linear_drag_function(points: Sequence[tuple[float, float]]) -> Function:
    # RocketPy treats raw lists as spline by default; linear+constant matches CSV drag parity.
    return Function(list(points), interpolation="linear", extrapolation="constant")


def _derive_trapezoidal_params(fins: FinSetSpec) -> tuple[float, float, float, float]:
    """Return (root_chord, tip_chord, span, sweep_length) preserving fin planform area."""
    if (
        fins.root_chord_m is not None
        and fins.tip_chord_m is not None
        and fins.span_m is not None
    ):
        return (
            fins.root_chord_m,
            fins.tip_chord_m,
            fins.span_m,
            0.0 if fins.sweep_length_m is None else float(fins.sweep_length_m),
        )

    pts = fins.shape_points_m
    area_m2 = _polygon_area_m2(pts)
    if len(pts) == 4:
        p0, p1, p2, p3 = pts
        root_chord = abs(p3[0] - p0[0])
        tip_chord = abs(p2[0] - p1[0])
        sweep_length = p1[0] - p0[0]
        if root_chord > 0.0 and (root_chord + tip_chord) > 0.0:
            span = (2.0 * area_m2) / (root_chord + tip_chord)
            return root_chord, tip_chord, span, sweep_length

    xs = [pt[0] for pt in pts]
    ys = [pt[1] for pt in pts]
    root_chord = _require_positive_finite(max(xs) - min(xs), "fin root_chord_m")
    span = _require_positive_finite(max(ys) - min(ys), "fin span_m")
    tip_chord = max(0.0, (2.0 * area_m2) / span - root_chord)
    return root_chord, tip_chord, span, 0.0


def _attach_fins(
    rkt: Rocket,
    *,
    fins: FinSetSpec,
    fin_geometry_mode: FinGeometryMode,
) -> None:
    if fin_geometry_mode == "freeform":
        rkt.add_free_form_fins(
            n=fins.count,
            shape_points=list(fins.shape_points_m),
            position=fins.position_m,
            cant_angle=fins.cant_angle_deg,
            radius=fins.radius_m,
            name=fins.name,
        )
        return
    if fin_geometry_mode == "trapezoidal":
        root_chord, tip_chord, span, sweep_length = _derive_trapezoidal_params(fins)
        rkt.add_trapezoidal_fins(
            n=fins.count,
            root_chord=root_chord,
            tip_chord=tip_chord,
            span=span,
            position=fins.position_m,
            cant_angle=fins.cant_angle_deg,
            sweep_length=sweep_length,
            radius=fins.radius_m,
            name=fins.name,
        )
        return
    raise ValueError(f"Unsupported fin_geometry_mode: {fin_geometry_mode!r}")


def build_rocket(
    prepared: PreparedRocketBuild,
    *,
    motor: SolidMotor | None = None,
    air_brake_controller: AirBrakeControllerProtocol | None = None,
) -> Rocket:
    """Assemble a RocketPy Rocket in nose_to_tail orientation from a PreparedRocketBuild."""
    rocket = prepared.rocket
    if rocket.coordinate_system != _ROCKET_COORDINATE_SYSTEM:
        raise GeometryValidationError(
            f"Rocket coordinate_system must be {_ROCKET_COORDINATE_SYSTEM!r}, "
            f"got {rocket.coordinate_system!r}"
        )

    resolved_motor = build_solid_motor(prepared.motor_build) if motor is None else motor
    power_off_fn = _to_linear_drag_function(prepared.power_off_drag_curve)
    power_on_fn = _to_linear_drag_function(prepared.power_on_drag_curve)

    rkt = Rocket(
        radius=rocket.radius_m,
        mass=prepared.dry_mass_kg,
        inertia=prepared.inertia_kg_m2,
        center_of_mass_without_motor=prepared.center_of_mass_without_motor_m,
        coordinate_system_orientation=_ROCKET_COORDINATE_SYSTEM,
        power_off_drag=power_off_fn,
        power_on_drag=power_on_fn,
    )

    nose = rocket.nose_cone
    rkt.add_nose(
        length=nose.length_m,
        kind=nose.kind.value,
        position=nose.position_m,
        bluffness=nose.bluffness,
        power=nose.power,
        name=nose.name,
        base_radius=nose.base_radius_m,
    )

    _attach_fins(rkt, fins=rocket.fins, fin_geometry_mode=prepared.fin_geometry_mode)

    rail_buttons = rocket.rail_buttons
    rkt.set_rail_buttons(
        upper_button_position=rail_buttons.upper_button_position_m,
        lower_button_position=rail_buttons.lower_button_position_m,
        angular_position=rail_buttons.angular_position_deg,
        radius=rail_buttons.radius_m,
    )

    for parachute in rocket.parachutes:
        rkt.add_parachute(
            name=parachute.name,
            cd_s=parachute.cd_s_m2,
            trigger=parachute.trigger,
            sampling_rate=parachute.sampling_rate_hz,
            lag=parachute.lag_s,
            noise=parachute.noise_std,
            radius=parachute.radius_m,
        )

    rkt.add_motor(resolved_motor, position=rocket.motor_position_m)

    if prepared.air_brakes_control is not None and prepared.air_brakes_control.enabled:
        if air_brake_controller is None:
            raise ValueError(
                "air_brake_controller is required when air_brakes_control.enabled is True"
            )
        attach_air_brakes(rkt, prepared, air_brake_controller)

    return rkt


__all__ = [
    "build_rocket",
]
