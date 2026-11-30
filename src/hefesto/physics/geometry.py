"""Pure geometry calculations and blocking casing-fit guards."""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal

from hefesto.domain import (
    BlueprintMarker,
    BlueprintPolygon,
    FinComponent,
    GeometryValidationError,
    GrainSpec,
    MotorSpec,
    NoseConeKind,
    PointMassComponent,
    RocketBlueprintGeometry,
    RocketSpec,
    TubeComponent,
)
from hefesto.physics.constants import (
    DEFAULT_DERIVATIVE_STEP_M,
    GEOMETRY_TOLERANCE_M,
    INCHES_PER_METER,
)
from hefesto.physics.inertia import InertiaContribution, compute_center_of_mass_m


def _require_finite(value: float, name: str) -> float:
    if not math.isfinite(value):
        raise GeometryValidationError(f"{name} must be finite, got {value!r}")
    return value


def _require_positive(value: float, name: str) -> float:
    _require_finite(value, name)
    if value <= 0.0:
        raise GeometryValidationError(f"{name} must be > 0, got {value!r}")
    return value


def _require_non_negative(value: float, name: str) -> float:
    _require_finite(value, name)
    if value < 0.0:
        raise GeometryValidationError(f"{name} must be >= 0, got {value!r}")
    return value


@dataclass(frozen=True)
class EffectiveGrainGeometry:
    """Equivalent single-grain BATES dimensions derived from an arbitrary grain stack."""

    grain_count: int
    total_propellant_length_m: float
    stack_length_m: float
    total_volume_m3: float
    effective_height_m: float
    effective_outer_radius_m: float
    effective_inner_radius_m: float


@dataclass(frozen=True)
class PolygonProperties:
    """2D polygon area and centroid computed with the Shoelace formula."""

    area_m2: float
    centroid_x_m: float
    centroid_y_m: float


@dataclass(frozen=True)
class RasaeroFinGeometry:
    """Trapezoidal fin dimensions converted to inches for RASAero export."""

    root_chord_in: float
    tip_chord_in: float
    sweep_distance_in: float
    span_in: float


def compute_grain_stack_length(
    grains: Sequence[GrainSpec],
    grain_separation_m: float,
) -> float:
    """Return total axial length of stacked grains including inter-grain gaps."""
    if not grains:
        raise GeometryValidationError("At least one propellant grain is required")
    _require_non_negative(grain_separation_m, "grain_separation_m")
    total_propellant = sum(_require_positive(grain.length_m, "grain.length_m") for grain in grains)
    return total_propellant + (len(grains) - 1) * grain_separation_m


def validate_grain_casing_dimensions(
    grains: Sequence[GrainSpec],
    grain_separation_m: float,
    casing_length_m: float,
    casing_inner_radius_m: float,
    internal_clearance_m: float = 0.0,
) -> None:
    """Enforce blocking axial and radial fit limits before instantiating RocketPy."""
    _require_positive(casing_length_m, "casing_length_m")
    _require_positive(casing_inner_radius_m, "casing_inner_radius_m")
    _require_non_negative(internal_clearance_m, "internal_clearance_m")
    if internal_clearance_m >= casing_length_m:
        raise GeometryValidationError(
            f"internal_clearance_m ({internal_clearance_m:.4f} m) must be less than "
            f"casing_length_m ({casing_length_m:.4f} m)"
        )

    stack_length_m = compute_grain_stack_length(grains, grain_separation_m)
    available_length_m = casing_length_m - internal_clearance_m
    if stack_length_m - available_length_m > GEOMETRY_TOLERANCE_M:
        raise GeometryValidationError(
            f"Grain stack {stack_length_m:.4f} m exceeds available casing "
            f"{available_length_m:.4f} m"
        )

    max_outer_radius_m = max(
        _require_positive(grain.outer_radius_m, "grain.outer_radius_m") for grain in grains
    )
    if max_outer_radius_m - casing_inner_radius_m > GEOMETRY_TOLERANCE_M:
        raise GeometryValidationError(
            f"Grain outer radius {max_outer_radius_m:.6f} m exceeds casing inner radius "
            f"{casing_inner_radius_m:.6f} m"
        )


def validate_grain_casing_fit(motor: MotorSpec) -> None:
    """Validate that a MotorSpec's propellant grains fit inside its motor casing."""
    validate_grain_casing_dimensions(
        grains=motor.grains,
        grain_separation_m=motor.grain_separation_m,
        casing_length_m=motor.casing.length_m,
        casing_inner_radius_m=motor.casing.inner_radius_m,
        internal_clearance_m=motor.casing.internal_clearance_m,
    )


def derive_effective_grain_geometry(
    grains: Sequence[GrainSpec],
    grain_separation_m: float = 0.0,
) -> EffectiveGrainGeometry:
    """Collapse a multi-grain BATES stack into RocketPy's volume-equivalent grain geometry."""
    stack_length_m = compute_grain_stack_length(grains, grain_separation_m)
    total_volume_m3 = 0.0
    total_propellant_length_m = 0.0
    weighted_outer_radius = 0.0

    for grain in grains:
        _require_positive(grain.outer_radius_m, "grain.outer_radius_m")
        _require_non_negative(grain.inner_radius_m, "grain.inner_radius_m")
        if grain.inner_radius_m >= grain.outer_radius_m:
            raise GeometryValidationError(
                f"grain.inner_radius_m ({grain.inner_radius_m}) must be < "
                f"grain.outer_radius_m ({grain.outer_radius_m})"
            )
        total_volume_m3 += hollow_cylinder_volume_m3(
            grain.outer_radius_m, grain.inner_radius_m, grain.length_m
        )
        total_propellant_length_m += grain.length_m
        weighted_outer_radius += grain.outer_radius_m * grain.length_m

    grain_count = len(grains)
    # Preserve exact dimensions when uniform to avoid 1-ULP drift in RocketPy burn ODEs.
    uniform_length = all(g.length_m == grains[0].length_m for g in grains)
    uniform_outer = all(g.outer_radius_m == grains[0].outer_radius_m for g in grains)
    uniform_inner = uniform_outer and all(
        g.inner_radius_m == grains[0].inner_radius_m for g in grains
    )
    effective_height_m = (
        grains[0].length_m if uniform_length else total_propellant_length_m / grain_count
    )
    effective_outer_radius_m = (
        grains[0].outer_radius_m
        if uniform_outer
        else weighted_outer_radius / total_propellant_length_m
    )
    if uniform_inner:
        effective_inner_radius_m = grains[0].inner_radius_m
    else:
        inner_sq = max(
            0.0,
            effective_outer_radius_m**2 - total_volume_m3 / (math.pi * total_propellant_length_m),
        )
        effective_inner_radius_m = math.sqrt(inner_sq)
    return EffectiveGrainGeometry(
        grain_count=grain_count,
        total_propellant_length_m=total_propellant_length_m,
        stack_length_m=stack_length_m,
        total_volume_m3=total_volume_m3,
        effective_height_m=effective_height_m,
        effective_outer_radius_m=effective_outer_radius_m,
        effective_inner_radius_m=effective_inner_radius_m,
    )


def hollow_cylinder_volume_m3(
    outer_radius_m: float,
    inner_radius_m: float,
    length_m: float,
) -> float:
    """Return the volume of a hollow cylindrical shell (or solid cylinder if inner_radius == 0)."""
    _require_positive(outer_radius_m, "outer_radius_m")
    _require_non_negative(inner_radius_m, "inner_radius_m")
    _require_positive(length_m, "length_m")
    if inner_radius_m > outer_radius_m:
        raise GeometryValidationError(
            f"inner_radius_m ({inner_radius_m}) cannot exceed outer_radius_m ({outer_radius_m})"
        )
    return math.pi * (outer_radius_m**2 - inner_radius_m**2) * length_m


def compute_polygon_properties(
    points_m: Sequence[tuple[float, float]],
) -> PolygonProperties:
    """Compute polygon area and centroid using the Shoelace formula."""
    if len(points_m) < 3:
        raise GeometryValidationError(
            f"Polygon requires at least 3 vertices, got {len(points_m)}"
        )

    for idx, (x_m, y_m) in enumerate(points_m):
        _require_finite(x_m, f"points_m[{idx}].x")
        _require_finite(y_m, f"points_m[{idx}].y")

    area_twice = 0.0
    cx_num = 0.0
    cy_num = 0.0
    count = len(points_m)
    for idx in range(count):
        x1, y1 = points_m[idx]
        x2, y2 = points_m[(idx + 1) % count]
        cross = x1 * y2 - x2 * y1
        area_twice += cross
        cx_num += (x1 + x2) * cross
        cy_num += (y1 + y2) * cross

    area_signed = area_twice / 2.0
    if math.isclose(area_signed, 0.0, abs_tol=1e-15):
        raise GeometryValidationError("Polygon has zero area (collinear or degenerate vertices)")

    return PolygonProperties(
        area_m2=abs(area_signed),
        centroid_x_m=cx_num / (6.0 * area_signed),
        centroid_y_m=cy_num / (6.0 * area_signed),
    )


def trapezoidal_fin_points_m(
    root_chord_m: float,
    tip_chord_m: float,
    sweep_length_m: float,
    span_le_m: float,
    span_te_m: float | None = None,
) -> tuple[tuple[float, float], ...]:
    """Build standard four-vertex fin planform coordinates in meters."""
    _require_positive(root_chord_m, "root_chord_m")
    _require_non_negative(tip_chord_m, "tip_chord_m")
    _require_finite(sweep_length_m, "sweep_length_m")
    _require_positive(span_le_m, "span_le_m")
    te_span = span_le_m if span_te_m is None else _require_positive(span_te_m, "span_te_m")
    return (
        (0.0, 0.0),
        (sweep_length_m, span_le_m),
        (sweep_length_m + tip_chord_m, te_span),
        (root_chord_m, 0.0),
    )


def fin_to_rasaero(
    root_chord_m: float,
    tip_chord_m: float,
    sweep_length_m: float,
    span_le_m: float,
    span_te_m: float | None = None,
    span_mode: Literal["le", "te", "mean"] = "mean",
) -> RasaeroFinGeometry:
    """Convert trapezoidal fin geometry from SI meters into RASAero inches."""
    _require_positive(root_chord_m, "root_chord_m")
    _require_non_negative(tip_chord_m, "tip_chord_m")
    _require_finite(sweep_length_m, "sweep_length_m")
    _require_positive(span_le_m, "span_le_m")
    te_span = span_le_m if span_te_m is None else _require_positive(span_te_m, "span_te_m")

    span_by_mode = {
        "le": span_le_m,
        "te": te_span,
        "mean": (span_le_m + te_span) / 2.0,
    }
    if span_mode not in span_by_mode:
        raise GeometryValidationError(f"Unsupported span_mode: {span_mode!r}")

    return RasaeroFinGeometry(
        root_chord_in=root_chord_m * INCHES_PER_METER,
        tip_chord_in=tip_chord_m * INCHES_PER_METER,
        sweep_distance_in=sweep_length_m * INCHES_PER_METER,
        span_in=span_by_mode[span_mode] * INCHES_PER_METER,
    )


def _conical_radius(x_m: float, length_m: float, base_radius_m: float) -> float:
    return base_radius_m * (x_m / length_m)


def _haack_radius(
    x_m: float,
    length_m: float,
    base_radius_m: float,
    haack_parameter: float = 1.0 / 3.0,
) -> float:
    """Evaluate the Haack series r(theta) with C=0 (Von Karman) or C=1/3 (LV-Haack)."""
    # Clamp argument to [-1, 1] to guard acos against endpoint rounding drift.
    arg = max(-1.0, min(1.0, 1.0 - 2.0 * x_m / length_m))
    theta = math.acos(arg)
    val = theta - math.sin(2.0 * theta) / 2.0
    if haack_parameter != 0.0:
        val += haack_parameter * math.sin(theta) ** 3
    return (base_radius_m / math.sqrt(math.pi)) * math.sqrt(max(0.0, val))


def _ogive_radius(x_m: float, length_m: float, base_radius_m: float) -> float:
    rho = (base_radius_m**2 + length_m**2) / (2.0 * base_radius_m)
    return math.sqrt(max(0.0, rho**2 - (length_m - x_m) ** 2)) + base_radius_m - rho


_NOSE_PROFILE_BY_KIND: dict[str, Callable[[float, float, float], float]] = {
    "conical": _conical_radius,
    "ogive": _ogive_radius,
}

# Haack series C constant per profile: 0 is Von Karman, 1/3 is LV-Haack.
_HAACK_PARAMETER_BY_KIND: dict[str, float] = {
    "lvhaack": 1.0 / 3.0,
    "von karman": 0.0,
}


def nose_cone_radius_at(
    x_m: float,
    length_m: float,
    base_radius_m: float,
    kind: NoseConeKind | str,
    power: float | None = None,
    haack_parameter: float | None = None,
) -> float:
    """Evaluate nose cone outer radius r(x) at axial station x_m from tip (0) to base (L)."""
    _require_positive(length_m, "length_m")
    _require_positive(base_radius_m, "base_radius_m")
    _require_finite(x_m, "x_m")
    if x_m < -GEOMETRY_TOLERANCE_M or x_m > length_m + GEOMETRY_TOLERANCE_M:
        raise GeometryValidationError(
            f"x_m ({x_m}) must lie within nose cone [0, {length_m}]"
        )
    x_clamped = max(0.0, min(length_m, x_m))
    kind_key = (kind.value if isinstance(kind, NoseConeKind) else kind).strip().lower()

    if kind_key == NoseConeKind.POWERSERIES.value:
        if power is None or not math.isfinite(power) or power <= 0.0:
            raise GeometryValidationError(
                f"power series nose cone requires positive finite power, got {power!r}"
            )
        return base_radius_m * ((x_clamped / length_m) ** power)

    default_haack_parameter = _HAACK_PARAMETER_BY_KIND.get(kind_key)
    if default_haack_parameter is not None:
        resolved_parameter = (
            default_haack_parameter if haack_parameter is None else haack_parameter
        )
        if not math.isfinite(resolved_parameter):
            raise GeometryValidationError(
                f"haack_parameter must be finite, got {resolved_parameter!r}"
            )
        return _haack_radius(x_clamped, length_m, base_radius_m, resolved_parameter)

    profile_fn = _NOSE_PROFILE_BY_KIND.get(kind_key)
    if profile_fn is None:
        raise GeometryValidationError(f"Unsupported nose cone profile kind: {kind!r}")
    return profile_fn(x_clamped, length_m, base_radius_m)


def nose_cone_slope_at(
    x_m: float,
    length_m: float,
    base_radius_m: float,
    kind: NoseConeKind | str,
    power: float | None = None,
    eps_m: float = DEFAULT_DERIVATIVE_STEP_M,
    haack_parameter: float | None = None,
) -> float:
    """Compute central-clamped finite-difference slope dr/dx along the nose cone profile."""
    _require_positive(length_m, "length_m")
    _require_positive(eps_m, "eps_m")
    _require_finite(x_m, "x_m")
    x_lo = max(0.0, x_m - eps_m)
    x_hi = min(length_m, x_m + eps_m)
    if x_hi <= x_lo:
        return 0.0
    r_lo = nose_cone_radius_at(
        x_lo, length_m, base_radius_m, kind, power=power, haack_parameter=haack_parameter
    )
    r_hi = nose_cone_radius_at(
        x_hi, length_m, base_radius_m, kind, power=power, haack_parameter=haack_parameter
    )
    return (r_hi - r_lo) / (x_hi - x_lo)


_BLUEPRINT_NOSE_SAMPLES = 28
_BLUEPRINT_SCALE_STEPS = (0.1, 0.2, 0.25, 0.5, 1.0, 2.0)


def _rect_polygon(
    x0: float, x1: float, y_bottom: float, y_top: float
) -> tuple[tuple[float, float], ...]:
    """Return closed 4-vertex counter-clockwise rectangle in (x_axial, y_radial) meters."""
    return ((x0, y_top), (x1, y_top), (x1, y_bottom), (x0, y_bottom))


def _diamond_polygon(
    cx: float,
    cy: float,
    half_x: float,
    half_y: float,
) -> tuple[tuple[float, float], ...]:
    """Return 4-vertex diamond centered at (cx, cy) for lumped mass representation."""
    return (
        (cx - half_x, cy),
        (cx, cy + half_y),
        (cx + half_x, cy),
        (cx, cy - half_y),
    )


def _compute_scale_bars(total_length_m: float) -> tuple[float, ...]:
    """Choose clean ruler ticks from 0 to total_length_m."""
    chosen_step = _BLUEPRINT_SCALE_STEPS[-1]
    for step in _BLUEPRINT_SCALE_STEPS:
        if total_length_m / step <= 8.0:
            chosen_step = step
            break
    ticks: list[float] = []
    idx = 0
    while True:
        val = round(idx * chosen_step, 6)
        if val >= total_length_m - 1e-6:
            break
        ticks.append(val)
        idx += 1
    ticks.append(round(total_length_m, 6))
    return tuple(ticks)


def _derive_dry_mass_and_cg(rocket: RocketSpec) -> tuple[float, float]:
    """Compute structural dry mass and axial CG without importing physics.structure."""
    contributions: list[InertiaContribution] = []
    for comp in rocket.components:
        if isinstance(comp, TubeComponent):
            vol = hollow_cylinder_volume_m3(
                comp.outer_radius_m, comp.inner_radius_m, comp.length_m
            )
            mass = (
                comp.mass_override_kg
                if comp.mass_override_kg is not None
                else vol * comp.density_kg_m3
            )
            cg = comp.cg_override_m if comp.cg_override_m is not None else comp.position_m
            contributions.append(InertiaContribution(comp.name, mass, cg, 0.0, 0.0))
        elif isinstance(comp, PointMassComponent):
            contributions.append(
                InertiaContribution(comp.name, comp.mass_kg, comp.position_m, 0.0, 0.0)
            )
        elif isinstance(comp, FinComponent):
            poly = compute_polygon_properties(comp.shape_points_m)
            mass = comp.count * comp.density_kg_m3 * poly.area_m2 * comp.thickness_m
            cg = comp.position_m + poly.centroid_x_m
            contributions.append(InertiaContribution(comp.name, mass, cg, 0.0, 0.0))

    if rocket.nose_cone.shell is not None:
        shell = rocket.nose_cone.shell
        contributions.append(
            InertiaContribution(shell.name, shell.mass_kg, shell.position_m, 0.0, 0.0)
        )

    if not contributions:
        return (
            rocket.dry_mass_override_kg if rocket.dry_mass_override_kg is not None else 1.0,
            rocket.center_of_mass_without_motor_m,
        )

    calc_mass = sum(item.mass_kg for item in contributions)
    cg_dry = compute_center_of_mass_m(contributions)
    resolved_mass = (
        rocket.dry_mass_override_kg if rocket.dry_mass_override_kg is not None else calc_mass
    )
    return resolved_mass, cg_dry


def _resolve_grain_stack_start_s(motor: MotorSpec) -> float:
    """Align grain stack start in nozzle_to_combustion_chamber so its CG matches motor spec."""
    stack_len = compute_grain_stack_length(motor.grains, motor.grain_separation_m)
    cursor = 0.0
    total_mass = 0.0
    moment = 0.0
    last_idx = len(motor.grains) - 1
    for idx, grain in enumerate(motor.grains):
        vol = hollow_cylinder_volume_m3(
            grain.outer_radius_m, grain.inner_radius_m, grain.length_m
        )
        mass = vol * motor.propellant_density_kg_m3
        moment += mass * (cursor + grain.length_m / 2.0)
        total_mass += mass
        cursor += grain.length_m + (motor.grain_separation_m if idx < last_idx else 0.0)
    cg_rel = moment / total_mass if total_mass > 0.0 else stack_len / 2.0
    max_start = max(0.0, motor.casing.length_m - stack_len)
    return max(0.0, min(max_start, motor.grains_center_of_mass_m - cg_rel))


def build_rocket_blueprint_geometry(
    rocket: RocketSpec,
    motor: MotorSpec | None = None,
    *,
    air_brake_preview_deployment: float = 0.65,
    cp_axial_m: float | None = None,
) -> RocketBlueprintGeometry:
    """Build deterministic 2D parametric blueprint polygons and markers in nose_to_tail meters.

    Coordinate convention:
    - ``x_axial_m = 0`` at the nose tip, increasing toward the tail (``nose_to_tail``).
    - ``y_radial_m = 0`` along the vehicle centerline, symmetric in ``+y`` and ``-y``.
    - Motor coordinates in ``nozzle_to_combustion_chamber`` map to ``x = motor_position_m - s``.
    """
    shapes: list[BlueprintPolygon] = []

    # 1. Nose cone (external, symmetric +y / -y)
    nose = rocket.nose_cone
    nose_base_r = nose.base_radius_m if nose.base_radius_m is not None else rocket.radius_m
    upper_pts: list[tuple[float, float]] = []
    lower_pts: list[tuple[float, float]] = []
    for idx in range(_BLUEPRINT_NOSE_SAMPLES + 1):
        frac = idx / _BLUEPRINT_NOSE_SAMPLES
        x_local = frac * nose.length_m
        r_val = nose_cone_radius_at(
            x_local,
            nose.length_m,
            nose_base_r,
            nose.kind,
            power=nose.power,
            haack_parameter=nose.haack_parameter,
        )
        x_abs = nose.position_m + x_local
        upper_pts.append((x_abs, r_val))
        if idx > 0:
            lower_pts.append((x_abs, -r_val))
    nose_polygon = tuple(upper_pts) + tuple(reversed(lower_pts))
    shapes.append(
        BlueprintPolygon(
            component_id="nose_cone",
            component_kind="nose_cone",
            label=nose.name,
            layer="external",
            points_m=nose_polygon,
            metadata_summary=(
                f"Perfil {nose.kind.value} · L={nose.length_m:.3f} m · "
                f"R={nose_base_r * 1000.0:.1f} mm · x={nose.position_m:.3f} m"
            ),
        )
    )

    # 2. Structural components (body tubes, internal couplers/rings/bulkheads, point masses)
    point_masses_by_lower_name: dict[str, PointMassComponent] = {}
    max_body_x = nose.position_m + nose.length_m

    for idx, comp in enumerate(rocket.components):
        comp_id = f"component:{idx}"
        if isinstance(comp, TubeComponent):
            x_start = max(0.0, comp.position_m - comp.length_m / 2.0)
            x_end = comp.position_m + comp.length_m / 2.0
            vol = hollow_cylinder_volume_m3(
                comp.outer_radius_m, comp.inner_radius_m, comp.length_m
            )
            mass_kg = (
                comp.mass_override_kg
                if comp.mass_override_kg is not None
                else vol * comp.density_kg_m3
            )
            summary = (
                f"Tubo · x={comp.position_m:.3f} m · L={comp.length_m:.3f} m · "
                f"R={comp.outer_radius_m * 1000.0:.1f} mm · m={mass_kg:.3f} kg"
            )
            is_external = comp.outer_radius_m >= rocket.radius_m - 1e-3
            if is_external:
                max_body_x = max(max_body_x, x_end)
                shapes.append(
                    BlueprintPolygon(
                        component_id=comp_id,
                        component_kind="body_tube",
                        label=comp.name,
                        layer="external",
                        points_m=_rect_polygon(
                            x_start, x_end, -comp.outer_radius_m, comp.outer_radius_m
                        ),
                        metadata_summary=summary,
                    )
                )
            elif comp.inner_radius_m <= 1e-6:
                shapes.append(
                    BlueprintPolygon(
                        component_id=comp_id,
                        component_kind="body_tube",
                        label=comp.name,
                        layer="internal",
                        points_m=_rect_polygon(
                            x_start, x_end, -comp.outer_radius_m, comp.outer_radius_m
                        ),
                        metadata_summary=summary,
                    )
                )
            else:
                shapes.append(
                    BlueprintPolygon(
                        component_id=comp_id,
                        component_kind="body_tube",
                        label=comp.name,
                        layer="internal",
                        points_m=_rect_polygon(
                            x_start, x_end, comp.inner_radius_m, comp.outer_radius_m
                        ),
                        metadata_summary=summary,
                    )
                )
                shapes.append(
                    BlueprintPolygon(
                        component_id=comp_id,
                        component_kind="body_tube",
                        label=comp.name,
                        layer="internal",
                        points_m=_rect_polygon(
                            x_start, x_end, -comp.outer_radius_m, -comp.inner_radius_m
                        ),
                        metadata_summary=summary,
                    )
                )
        elif isinstance(comp, PointMassComponent):
            point_masses_by_lower_name[comp.name.lower()] = comp
            half_size = min(
                0.65 * rocket.radius_m,
                max(0.018, 0.015 + 0.018 * math.sqrt(comp.mass_kg)),
            )
            x_center = max(half_size, comp.position_m)
            shapes.append(
                BlueprintPolygon(
                    component_id=comp_id,
                    component_kind="point_mass",
                    label=comp.name,
                    layer="internal",
                    points_m=_diamond_polygon(x_center, 0.0, half_size, half_size),
                    metadata_summary=(
                        f"Massa pontual · x={comp.position_m:.3f} m · m={comp.mass_kg:.3f} kg"
                    ),
                )
            )

    # 3. Fin set (external, symmetric +y / -y)
    fins = rocket.fins
    fin_base_r = fins.radius_m if fins.radius_m is not None else rocket.radius_m
    fin_comp = next((c for c in rocket.components if isinstance(c, FinComponent)), None)
    fin_mass_text = ""
    if fin_comp is not None:
        fin_poly_props = compute_polygon_properties(fin_comp.shape_points_m)
        fin_mass_kg = (
            fin_comp.count * fin_comp.density_kg_m3 * fin_poly_props.area_m2 * fin_comp.thickness_m
        )
        fin_mass_text = f" · m={fin_mass_kg:.3f} kg"
    fin_summary = (
        f"Aletas ({fins.count}×) · x={fins.position_m:.3f} m{fin_mass_text}"
    )
    upper_fin = tuple(
        (max(0.0, fins.position_m + px), fin_base_r + abs(py)) for px, py in fins.shape_points_m
    )
    lower_fin = tuple(
        (max(0.0, fins.position_m + px), -(fin_base_r + abs(py))) for px, py in fins.shape_points_m
    )
    shapes.append(
        BlueprintPolygon(
            component_id="fin_set",
            component_kind="fin_set",
            label=fins.name,
            layer="external",
            points_m=upper_fin,
            metadata_summary=fin_summary,
        )
    )
    shapes.append(
        BlueprintPolygon(
            component_id="fin_set",
            component_kind="fin_set",
            label=fins.name,
            layer="external",
            points_m=lower_fin,
            metadata_summary=fin_summary,
        )
    )

    # 4. Rail buttons (external, upper and lower along +y)
    rb = rocket.rail_buttons
    rb_half_x = 0.012
    rb_height = max(0.010, min(0.025, rb.radius_m if rb.radius_m is not None else 0.015))
    rb_summary = (
        f"Botões de trilho · sup={rb.upper_button_position_m:.3f} m · "
        f"inf={rb.lower_button_position_m:.3f} m"
    )
    for btn_pos in (rb.upper_button_position_m, rb.lower_button_position_m):
        x0 = max(0.0, btn_pos - rb_half_x)
        x1 = btn_pos + rb_half_x
        shapes.append(
            BlueprintPolygon(
                component_id="rail_buttons",
                component_kind="rail_buttons",
                label="Rail Buttons",
                layer="external",
                points_m=_rect_polygon(x0, x1, rocket.radius_m, rocket.radius_m + rb_height),
                metadata_summary=rb_summary,
            )
        )

    # 5. Parachutes (internal recovery bay capsules)
    nose_end_x = nose.position_m + nose.length_m
    for p_idx, chute in enumerate(rocket.parachutes):
        chute_key = chute.name.lower()
        matched_pm = next(
            (pm for pm_name, pm in point_masses_by_lower_name.items() if chute_key in pm_name),
            None,
        )
        cx = matched_pm.position_m if matched_pm is not None else (nose_end_x + 0.14 + p_idx * 0.14)
        half_len = min(0.11, max(0.04, 0.03 + 0.035 * chute.cd_s_m2))
        half_r = min(0.60 * rocket.radius_m, max(0.02, 0.45 * rocket.radius_m))
        x0 = max(0.0, cx - half_len)
        x1 = x0 + 2.0 * half_len
        shapes.append(
            BlueprintPolygon(
                component_id=f"parachute:{p_idx}",
                component_kind="parachute",
                label=f"Paraquedas: {chute.name}",
                layer="internal",
                points_m=_rect_polygon(x0, x1, -half_r, half_r),
                metadata_summary=(
                    f"Paraquedas · Cd·S={chute.cd_s_m2:.2f} m² · "
                    f"gatilho={chute.trigger} · x={cx:.3f} m"
                ),
            )
        )

    # 6. Motor casing and grains (cutaway, nozzle_to_combustion_chamber -> nose_to_tail)
    if motor is not None:
        casing = motor.casing
        casing_x_aft = max(0.0, rocket.motor_position_m)
        casing_x_front = max(0.0, rocket.motor_position_m - casing.length_m)
        casing_r_in = casing.inner_radius_m
        casing_r_out = casing.outer_radius_m
        casing_summary = (
            f"Carcaça {motor.name} · L={casing.length_m:.3f} m · "
            f"x=[{casing_x_front:.3f}, {casing_x_aft:.3f}] m · m_seca={casing.dry_mass_kg:.3f} kg"
        )
        shapes.append(
            BlueprintPolygon(
                component_id="motor_casing",
                component_kind="motor_casing",
                label=f"Carcaça ({motor.name})",
                layer="internal",
                points_m=_rect_polygon(casing_x_front, casing_x_aft, casing_r_in, casing_r_out),
                metadata_summary=casing_summary,
            )
        )
        shapes.append(
            BlueprintPolygon(
                component_id="motor_casing",
                component_kind="motor_casing",
                label=f"Carcaça ({motor.name})",
                layer="internal",
                points_m=_rect_polygon(casing_x_front, casing_x_aft, -casing_r_out, -casing_r_in),
                metadata_summary=casing_summary,
            )
        )

        # Propellant grains with visible central port
        s_cursor = _resolve_grain_stack_start_s(motor)
        last_g_idx = len(motor.grains) - 1
        for g_idx, grain in enumerate(motor.grains):
            s_aft = s_cursor
            s_front = s_cursor + grain.length_m
            x_front = max(0.0, rocket.motor_position_m - s_front)
            x_aft = max(x_front + 1e-4, rocket.motor_position_m - s_aft)
            grain_vol = hollow_cylinder_volume_m3(
                grain.outer_radius_m, grain.inner_radius_m, grain.length_m
            )
            grain_mass_kg = grain_vol * motor.propellant_density_kg_m3
            grain_summary = (
                f"Grão #{g_idx + 1} ({motor.propellant_name}) · L={grain.length_m:.3f} m · "
                f"port={grain.inner_radius_m * 2000.0:.1f} mm · m={grain_mass_kg:.3f} kg"
            )
            shapes.append(
                BlueprintPolygon(
                    component_id=f"propellant_grain:{g_idx}",
                    component_kind="propellant_grain",
                    label=f"Grão #{g_idx + 1}",
                    layer="internal",
                    points_m=_rect_polygon(
                        x_front, x_aft, grain.inner_radius_m, grain.outer_radius_m
                    ),
                    metadata_summary=grain_summary,
                )
            )
            shapes.append(
                BlueprintPolygon(
                    component_id=f"propellant_grain:{g_idx}",
                    component_kind="propellant_grain",
                    label=f"Grão #{g_idx + 1}",
                    layer="internal",
                    points_m=_rect_polygon(
                        x_front, x_aft, -grain.outer_radius_m, -grain.inner_radius_m
                    ),
                    metadata_summary=grain_summary,
                )
            )
            s_cursor += grain.length_m + (motor.grain_separation_m if g_idx < last_g_idx else 0.0)

    # 7. Air brakes (control layer, only when installed)
    if rocket.air_brakes is not None:
        ab = rocket.air_brakes
        deploy_frac = max(0.15, min(1.0, air_brake_preview_deployment))
        blade_span = max(
            0.18 * rocket.radius_m,
            min(1.15 * rocket.radius_m, math.sqrt(ab.reference_area_m2) * 0.55 * deploy_frac),
        )
        blade_half_thick = max(0.008, min(0.020, 0.14 * rocket.radius_m))
        # Place air-brake station forward of the fin set on the main body tube.
        ab_x = min(max_body_x - 0.12, max(nose_end_x + 0.12, fins.position_m - 0.25))
        ab_x0 = max(0.0, ab_x - blade_half_thick)
        ab_x1 = ab_x + blade_half_thick
        ab_summary = (
            f"Air Brake ({ab.name}) · S_ref={ab.reference_area_m2:.4f} m² · "
            f"taxa={ab.actuator.max_rate_per_s:.2f}/s · x={ab_x:.3f} m"
        )
        shapes.append(
            BlueprintPolygon(
                component_id="air_brake",
                component_kind="air_brake",
                label=ab.name,
                layer="control",
                points_m=_rect_polygon(
                    ab_x0, ab_x1, rocket.radius_m, rocket.radius_m + blade_span
                ),
                metadata_summary=ab_summary,
            )
        )
        shapes.append(
            BlueprintPolygon(
                component_id="air_brake",
                component_kind="air_brake",
                label=ab.name,
                layer="control",
                points_m=_rect_polygon(
                    ab_x0, ab_x1, -(rocket.radius_m + blade_span), -rocket.radius_m
                ),
                metadata_summary=ab_summary,
            )
        )

    # 8. Bounds, ruler ticks, and CG/CP markers
    total_len = max(x for shape in shapes for x, _ in shape.points_m)
    max_rad = max(abs(y) for shape in shapes for _, y in shape.points_m)

    dry_mass_kg, cg_dry_m = _derive_dry_mass_and_cg(rocket)
    markers: list[BlueprintMarker] = [
        BlueprintMarker(
            kind="cg_dry",
            label=f"CG Seco ({cg_dry_m:.3f} m)",
            x_axial_m=cg_dry_m,
        )
    ]

    if motor is not None:
        prop_mass_kg = (
            sum(
                hollow_cylinder_volume_m3(g.outer_radius_m, g.inner_radius_m, g.length_m)
                for g in motor.grains
            )
            * motor.propellant_density_kg_m3
        )
        x_motor_dry = rocket.motor_position_m - motor.casing.center_of_dry_mass_m
        x_grains_cg = rocket.motor_position_m - motor.grains_center_of_mass_m
        total_loaded_mass = dry_mass_kg + motor.casing.dry_mass_kg + prop_mass_kg
        cg_loaded_m = (
            dry_mass_kg * cg_dry_m
            + motor.casing.dry_mass_kg * x_motor_dry
            + prop_mass_kg * x_grains_cg
        ) / total_loaded_mass
        markers.append(
            BlueprintMarker(
                kind="cg_loaded",
                label=f"CG Carregado ({cg_loaded_m:.3f} m)",
                x_axial_m=cg_loaded_m,
            )
        )

    if cp_axial_m is not None and math.isfinite(cp_axial_m):
        markers.append(
            BlueprintMarker(
                kind="cp",
                label=f"CP ({cp_axial_m:.3f} m)",
                x_axial_m=cp_axial_m,
            )
        )

    return RocketBlueprintGeometry(
        total_length_m=total_len,
        max_radius_m=max_rad,
        shapes=tuple(shapes),
        markers=tuple(markers),
        scale_bars_m=_compute_scale_bars(total_len),
    )


__all__ = [
    "EffectiveGrainGeometry",
    "PolygonProperties",
    "RasaeroFinGeometry",
    "build_rocket_blueprint_geometry",
    "compute_grain_stack_length",
    "compute_polygon_properties",
    "derive_effective_grain_geometry",
    "fin_to_rasaero",
    "hollow_cylinder_volume_m3",
    "nose_cone_radius_at",
    "nose_cone_slope_at",
    "trapezoidal_fin_points_m",
    "validate_grain_casing_dimensions",
    "validate_grain_casing_fit",
]
