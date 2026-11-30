"""Pure burnout-CG air-brake axial placement, exclusion zones, and free-bay analysis."""

from __future__ import annotations

import math

from hefesto.domain import (
    AirBrakePlacementCandidate,
    AirBrakePlacementReport,
    AxialExclusionZone,
    FreeAxialBay,
    GeometryValidationError,
    MotorSpec,
    PlacementRankKind,
    PointMassComponent,
    RocketSpec,
    TubeComponent,
)
from hefesto.physics.aerodynamics import compute_barrowman_cp
from hefesto.physics.geometry import hollow_cylinder_volume_m3
from hefesto.physics.structure import derive_rocket_structure

_BOUNDARY_TOL_M = 1e-9
_FIN_WAKE_WARNING_CALIBERS = 2.0
_MIN_LOADED_STATIC_MARGIN_CAL = 1.5
_RAIL_BUTTON_HALF_LENGTH_M = 0.02


def _fin_root_chord_m(rocket: RocketSpec) -> float:
    """Return fin root chord along the body surface in meters."""
    if rocket.fins.root_chord_m is not None:
        return rocket.fins.root_chord_m
    points = rocket.fins.shape_points_m
    min_y = min(y for _, y in points)
    count = len(points)
    root_edges = [
        abs(points[(idx + 1) % count][0] - points[idx][0])
        for idx in range(count)
        if abs(points[idx][1] - min_y) <= 1e-9
        and abs(points[(idx + 1) % count][1] - min_y) <= 1e-9
    ]
    if root_edges:
        return max(root_edges)
    xs = [x for x, _ in points]
    return max(xs) - min(xs)


def _find_linked_point_mass(
    rocket: RocketSpec,
    linked_point_mass_id: str | None,
) -> tuple[int, PointMassComponent] | None:
    """Locate a PointMassComponent by name or component:<idx> identifier."""
    if not linked_point_mass_id:
        return None
    cleaned = linked_point_mass_id.strip()
    if not cleaned:
        return None
    for idx, comp in enumerate(rocket.components):
        if isinstance(comp, PointMassComponent) and (
            comp.name == cleaned or f"component:{idx}" == cleaned
        ):
            return idx, comp
    lower = cleaned.lower()
    for idx, comp in enumerate(rocket.components):
        if isinstance(comp, PointMassComponent) and comp.name.lower() == lower:
            return idx, comp
    return None


def _merge_intervals(
    intervals: list[tuple[float, float]],
    clip_start: float,
    clip_end: float,
) -> list[tuple[float, float]]:
    """Clip intervals to [clip_start, clip_end] and merge overlapping/touching spans."""
    clipped: list[tuple[float, float]] = []
    for start, end in intervals:
        s = max(clip_start, start)
        e = min(clip_end, end)
        if e > s + _BOUNDARY_TOL_M:
            clipped.append((s, e))
    if not clipped:
        return []
    clipped.sort(key=lambda pair: pair[0])
    merged: list[tuple[float, float]] = [clipped[0]]
    for start, end in clipped[1:]:
        prev_start, prev_end = merged[-1]
        if start <= prev_end + _BOUNDARY_TOL_M:
            merged[-1] = (prev_start, max(prev_end, end))
        else:
            merged.append((start, end))
    return merged


def _intervals_overlap(a0: float, a1: float, b0: float, b1: float) -> bool:
    return max(a0, b0) < min(a1, b1) - _BOUNDARY_TOL_M


def analyze_air_brake_placement(
    rocket: RocketSpec,
    motor: MotorSpec | None = None,
    *,
    candidate_position_m: float | None = None,
    module_length_m: float | None = None,
    clearance_m: float | None = None,
    mass_kg: float | None = None,
    linked_point_mass_id: str | None = None,
    extra_exclusions: tuple[tuple[str, float, float], ...] = (),
    parachute_half_length_m: float = 0.08,
    point_mass_half_length_m: float = 0.04,
) -> AirBrakePlacementReport:
    """Map blocked axial zones, find free bays, and rank air-brake stations vs burnout CG."""
    resolved_motor = motor if motor is not None else rocket.motor
    ab = rocket.air_brakes
    resolved_module_len = (
        float(module_length_m)
        if module_length_m is not None
        else (ab.module_length_m if ab is not None else 0.12)
    )
    resolved_clearance = (
        float(clearance_m)
        if clearance_m is not None
        else (ab.clearance_m if ab is not None else 0.015)
    )
    if not math.isfinite(resolved_module_len) or resolved_module_len <= 0.0:
        raise ValueError(f"module_length_m must be finite and > 0, got {resolved_module_len!r}")
    if not math.isfinite(resolved_clearance) or resolved_clearance < 0.0:
        raise ValueError(f"clearance_m must be finite and >= 0, got {resolved_clearance!r}")

    resolved_linked_id = (
        linked_point_mass_id
        if linked_point_mass_id is not None
        else (ab.linked_point_mass_id if ab is not None else None)
    )
    linked_match = _find_linked_point_mass(rocket, resolved_linked_id)
    linked_idx = linked_match[0] if linked_match is not None else None
    linked_pm = linked_match[1] if linked_match is not None else None

    if linked_pm is not None:
        effective_mass_kg = linked_pm.mass_kg
    elif mass_kg is not None:
        effective_mass_kg = float(mass_kg)
    elif ab is not None:
        effective_mass_kg = ab.mass_kg
    else:
        effective_mass_kg = 0.0

    if not math.isfinite(effective_mass_kg) or effective_mass_kg < 0.0:
        raise ValueError(f"mass_kg must be finite and >= 0, got {effective_mass_kg!r}")

    resolved_candidate = (
        float(candidate_position_m)
        if candidate_position_m is not None
        else (ab.axial_position_m if ab is not None else None)
    )
    if resolved_candidate is not None and (
        not math.isfinite(resolved_candidate) or resolved_candidate < 0.0
    ):
        raise ValueError(
            f"candidate_position_m must be finite and >= 0, got {resolved_candidate!r}"
        )

    # 1. Fuselage cylindrical span
    nose_start = rocket.nose_cone.position_m
    nose_end = rocket.nose_cone.position_m + rocket.nose_cone.length_m
    ext_tubes = [
        comp
        for comp in rocket.components
        if isinstance(comp, TubeComponent) and comp.outer_radius_m >= rocket.radius_m - 1e-3
    ]
    if ext_tubes:
        fuselage_start_m = max(
            nose_end,
            min(max(0.0, t.position_m - t.length_m / 2.0) for t in ext_tubes),
        )
        fuselage_end_m = max(t.position_m + t.length_m / 2.0 for t in ext_tubes)
    else:
        fuselage_start_m = nose_end
        fuselage_end_m = max(nose_end + 0.1, rocket.motor_position_m)

    # 2. Exclusion zones (nose_to_tail)
    zones: list[AxialExclusionZone] = [
        AxialExclusionZone(
            zone_id="nose_cone",
            label=f"Ogiva ({rocket.nose_cone.name})",
            reason="nose_cone",
            x_start_m=max(0.0, nose_start),
            x_end_m=max(0.0, nose_end),
            severity="hard",
        ),
        AxialExclusionZone(
            zone_id="motor_casing",
            label=f"Carcaça do Motor ({resolved_motor.name})",
            reason="motor_casing",
            x_start_m=max(0.0, rocket.motor_position_m - resolved_motor.casing.length_m),
            x_end_m=max(0.0, rocket.motor_position_m),
            severity="hard",
        ),
        AxialExclusionZone(
            zone_id="fin_tabs",
            label=f"Abas das Aletas ({rocket.fins.name})",
            reason="fin_tabs",
            x_start_m=max(0.0, rocket.fins.position_m),
            x_end_m=max(0.0, rocket.fins.position_m + _fin_root_chord_m(rocket)),
            severity="hard",
        ),
    ]

    point_masses_by_lower: dict[str, PointMassComponent] = {}
    for idx, comp in enumerate(rocket.components):
        if isinstance(comp, TubeComponent) and comp.outer_radius_m < rocket.radius_m - 1e-3:
            zones.append(
                AxialExclusionZone(
                    zone_id=f"internal_tube:{idx}",
                    label=comp.name,
                    reason="internal_tube",
                    x_start_m=max(0.0, comp.position_m - comp.length_m / 2.0),
                    x_end_m=max(0.0, comp.position_m + comp.length_m / 2.0),
                    severity="hard",
                )
            )
        elif isinstance(comp, PointMassComponent):
            point_masses_by_lower[comp.name.lower()] = comp
            if linked_idx is not None and idx == linked_idx:
                continue
            zones.append(
                AxialExclusionZone(
                    zone_id=f"point_mass:{idx}",
                    label=comp.name,
                    reason="point_mass",
                    x_start_m=max(0.0, comp.position_m - point_mass_half_length_m),
                    x_end_m=max(0.0, comp.position_m + point_mass_half_length_m),
                    severity="hard",
                )
            )

    for p_idx, chute in enumerate(rocket.parachutes):
        chute_key = chute.name.lower()
        matched_pm = next(
            (pm for pm_name, pm in point_masses_by_lower.items() if chute_key in pm_name),
            None,
        )
        cx = matched_pm.position_m if matched_pm is not None else (nose_end + 0.14 + p_idx * 0.14)
        zones.append(
            AxialExclusionZone(
                zone_id=f"parachute:{p_idx}",
                label=f"Paraquedas ({chute.name})",
                reason="parachute",
                x_start_m=max(0.0, cx - parachute_half_length_m),
                x_end_m=max(0.0, cx + parachute_half_length_m),
                severity="hard",
            )
        )

    for c_idx, (c_label, c_start, c_end) in enumerate(extra_exclusions):
        lo = max(0.0, min(float(c_start), float(c_end)))
        hi = max(lo, max(float(c_start), float(c_end)))
        zones.append(
            AxialExclusionZone(
                zone_id=f"custom:{c_idx}",
                label=c_label.strip() or f"Zona Custom #{c_idx + 1}",
                reason="custom",
                x_start_m=lo,
                x_end_m=hi,
                severity="hard",
            )
        )

    for rb_tag, rb_label, rb_pos in (
        ("upper", "Botão de Trilho Superior", rocket.rail_buttons.upper_button_position_m),
        ("lower", "Botão de Trilho Inferior", rocket.rail_buttons.lower_button_position_m),
    ):
        zones.append(
            AxialExclusionZone(
                zone_id=f"rail_button:{rb_tag}",
                label=rb_label,
                reason="rail_buttons",
                x_start_m=max(0.0, rb_pos - _RAIL_BUTTON_HALF_LENGTH_M),
                x_end_m=max(0.0, rb_pos + _RAIL_BUTTON_HALF_LENGTH_M),
                severity="advisory",
            )
        )

    # 3. Free bays = complement of merged hard zones inside [fuselage_start_m, fuselage_end_m]
    hard_zones = [z for z in zones if z.severity == "hard"]
    advisory_zones = [z for z in zones if z.severity == "advisory"]
    merged_hard = _merge_intervals(
        [(z.x_start_m, z.x_end_m) for z in hard_zones],
        fuselage_start_m,
        fuselage_end_m,
    )

    gaps: list[tuple[float, float]] = []
    cursor = fuselage_start_m
    for h_start, h_end in merged_hard:
        if h_start > cursor + _BOUNDARY_TOL_M:
            gaps.append((cursor, h_start))
        cursor = max(cursor, h_end)
    if fuselage_end_m > cursor + _BOUNDARY_TOL_M:
        gaps.append((cursor, fuselage_end_m))

    required_span = resolved_module_len + 2.0 * resolved_clearance
    half_footprint = 0.5 * required_span
    free_bays: list[FreeAxialBay] = []
    for gap_start, gap_end in gaps:
        gap_len = gap_end - gap_start
        if gap_len + _BOUNDARY_TOL_M < required_span:
            continue
        u_min = gap_start + half_footprint
        u_max = max(u_min, gap_end - half_footprint)
        free_bays.append(
            FreeAxialBay(
                bay_id=f"bay:{len(free_bays) + 1}",
                x_start_m=gap_start,
                x_end_m=gap_end,
                length_m=gap_len,
                usable_center_min_m=u_min,
                usable_center_max_m=u_max,
            )
        )

    # 4. Coupled burnout CG (structure dry + empty motor casing once, zero propellant)
    summary = derive_rocket_structure(rocket)
    struct_mass = (
        rocket.dry_mass_override_kg
        if rocket.dry_mass_override_kg is not None
        else summary.dry_mass_kg
    )
    struct_moment = struct_mass * summary.center_of_mass_m
    case_mass = resolved_motor.casing.dry_mass_kg
    case_cg = rocket.motor_position_m - resolved_motor.casing.center_of_dry_mass_m

    burnout_mass_before = struct_mass + case_mass
    burnout_moment_before = struct_moment + case_mass * case_cg
    burnout_cg_before_m = burnout_moment_before / burnout_mass_before

    if linked_pm is not None:
        m_resto = max(_BOUNDARY_TOL_M, burnout_mass_before - linked_pm.mass_kg)
        moment_resto = burnout_moment_before - linked_pm.mass_kg * linked_pm.position_m
    else:
        m_resto = burnout_mass_before
        moment_resto = burnout_moment_before
    x_cg_resto = moment_resto / m_resto

    prop_mass = (
        sum(
            hollow_cylinder_volume_m3(g.outer_radius_m, g.inner_radius_m, g.length_m)
            for g in resolved_motor.grains
        )
        * resolved_motor.propellant_density_kg_m3
    )
    prop_cg = rocket.motor_position_m - resolved_motor.grains_center_of_mass_m
    loaded_cg_before_m = (burnout_moment_before + prop_mass * prop_cg) / (
        burnout_mass_before + prop_mass
    )

    cp_axial_m: float | None = None
    try:
        cp_axial_m = compute_barrowman_cp(rocket, resolved_motor).cp_axial_m
    except (ValueError, GeometryValidationError):
        cp_axial_m = None

    d_ref = 2.0 * rocket.radius_m

    def _evaluate_station(
        x_ab: float,
        rank_kind: PlacementRankKind,
        bay_id: str | None,
    ) -> AirBrakePlacementCandidate:
        m_after = m_resto + effective_mass_kg
        cg_after = (moment_resto + effective_mass_kg * x_ab) / m_after
        offset_m = x_ab - cg_after
        offset_cal = offset_m / d_ref
        loaded_cg_after = (moment_resto + effective_mass_kg * x_ab + prop_mass * prop_cg) / (
            m_after + prop_mass
        )
        sm_burnout = (cp_axial_m - cg_after) / d_ref if cp_axial_m is not None else None
        sm_loaded = (cp_axial_m - loaded_cg_after) / d_ref if cp_axial_m is not None else None
        dist_fin_le = rocket.fins.position_m - x_ab

        fp_start = x_ab - half_footprint
        fp_end = x_ab + half_footprint
        warnings: list[str] = []
        is_valid = True

        if (
            fp_start < fuselage_start_m - _BOUNDARY_TOL_M
            or fp_end > fuselage_end_m + _BOUNDARY_TOL_M
        ):
            is_valid = False
            warnings.append(
                f"Módulo [{fp_start:.3f}, {fp_end:.3f}] m extrapola a fuselagem útil "
                f"[{fuselage_start_m:.3f}, {fuselage_end_m:.3f}] m."
            )

        colliding_hard = [
            z.label
            for z in hard_zones
            if _intervals_overlap(fp_start, fp_end, z.x_start_m, z.x_end_m)
        ]
        if colliding_hard:
            is_valid = False
            warnings.append(f"Colisão com zona bloqueada: {', '.join(colliding_hard)}.")

        if offset_m < -1e-6:
            warnings.append(
                f"Estação {abs(offset_m) * 1000.0:.1f} mm à frente do CG de burnout "
                "(pode gerar momento desestabilizador com ângulo de ataque)."
            )

        if dist_fin_le < _FIN_WAKE_WARNING_CALIBERS * d_ref:
            warnings.append(
                f"Proximidade de esteira às aletas ({dist_fin_le / d_ref:.2f} cal < "
                f"{_FIN_WAKE_WARNING_CALIBERS:.1f} cal): defase angularmente as pás "
                "em relação às aletas."
            )

        colliding_advisory = [
            z.label
            for z in advisory_zones
            if _intervals_overlap(fp_start, fp_end, z.x_start_m, z.x_end_m)
        ]
        if colliding_advisory:
            warnings.append(
                f"Interferência radial potencial com: {', '.join(colliding_advisory)}."
            )

        if sm_loaded is not None and sm_loaded < _MIN_LOADED_STATIC_MARGIN_CAL:
            warnings.append(
                f"Margem estática carregada baixa ({sm_loaded:.2f} cal < "
                f"{_MIN_LOADED_STATIC_MARGIN_CAL:.1f} cal)."
            )

        return AirBrakePlacementCandidate(
            rank_kind=rank_kind,
            bay_id=bay_id,
            axial_position_m=x_ab,
            burnout_cg_before_m=burnout_cg_before_m,
            burnout_cg_after_m=cg_after,
            offset_from_burnout_cg_m=offset_m,
            offset_from_burnout_cg_cal=offset_cal,
            distance_to_fin_leading_edge_m=dist_fin_le,
            burnout_static_margin_cal=sm_burnout,
            loaded_static_margin_cal=sm_loaded,
            is_valid=is_valid,
            warnings=tuple(warnings),
        )

    # 5. Ranked recommendations across free bays
    recommended_closest: AirBrakePlacementCandidate | None = None
    recommended_stabilizing: AirBrakePlacementCandidate | None = None

    if free_bays:
        closest_candidates = [
            _evaluate_station(
                min(bay.usable_center_max_m, max(bay.usable_center_min_m, x_cg_resto)),
                "closest_to_burnout_cg",
                bay.bay_id,
            )
            for bay in free_bays
        ]
        recommended_closest = min(
            closest_candidates,
            key=lambda c: (abs(c.offset_from_burnout_cg_m), c.offset_from_burnout_cg_m < 0.0),
        )

        stabilizing_candidates = [
            _evaluate_station(
                max(bay.usable_center_min_m, x_cg_resto),
                "closest_stabilizing",
                bay.bay_id,
            )
            for bay in free_bays
            if bay.usable_center_max_m >= x_cg_resto - _BOUNDARY_TOL_M
        ]
        if stabilizing_candidates:
            recommended_stabilizing = min(
                stabilizing_candidates,
                key=lambda c: abs(c.offset_from_burnout_cg_m),
            )

    current_evaluation: AirBrakePlacementCandidate | None = None
    if resolved_candidate is not None:
        containing_bay = next(
            (
                bay.bay_id
                for bay in free_bays
                if bay.usable_center_min_m - _BOUNDARY_TOL_M
                <= resolved_candidate
                <= bay.usable_center_max_m + _BOUNDARY_TOL_M
            ),
            None,
        )
        current_evaluation = _evaluate_station(
            resolved_candidate,
            "current_position",
            containing_bay,
        )

    return AirBrakePlacementReport(
        burnout_cg_m=burnout_cg_before_m,
        loaded_cg_m=loaded_cg_before_m,
        cp_axial_m=cp_axial_m,
        fuselage_start_m=fuselage_start_m,
        fuselage_end_m=fuselage_end_m,
        module_length_m=resolved_module_len,
        clearance_m=resolved_clearance,
        effective_module_mass_kg=effective_mass_kg,
        exclusion_zones=tuple(zones),
        free_bays=tuple(free_bays),
        recommended_closest=recommended_closest,
        recommended_stabilizing=recommended_stabilizing,
        current_evaluation=current_evaluation,
    )


__all__ = ["analyze_air_brake_placement"]
