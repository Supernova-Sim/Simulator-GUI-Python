"""Pure 2D parametric rocket blueprint geometry (nose_to_tail, SI meters, zero I/O)."""

from __future__ import annotations

import math

from hefesto.domain import (
    BlueprintMarker,
    BlueprintPolygon,
    FinComponent,
    GeometryValidationError,
    MotorSpec,
    PointMassComponent,
    RocketBlueprintGeometry,
    RocketSpec,
    TubeComponent,
)
from hefesto.physics.aerodynamics import compute_barrowman_cp
from hefesto.physics.geometry import (
    compute_grain_stack_length,
    compute_polygon_properties,
    hollow_cylinder_volume_m3,
    nose_cone_radius_at,
)
from hefesto.physics.structure import derive_rocket_structure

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


def _resolve_dry_mass_and_cg(rocket: RocketSpec) -> tuple[float, float]:
    """Derive structural dry mass and axial CG directly via physics.structure."""
    if not rocket.components and rocket.nose_cone.shell is None:
        return (
            rocket.dry_mass_override_kg if rocket.dry_mass_override_kg is not None else 1.0,
            rocket.center_of_mass_without_motor_m,
        )
    summary = derive_rocket_structure(rocket)
    resolved_mass = (
        rocket.dry_mass_override_kg
        if rocket.dry_mass_override_kg is not None
        else summary.dry_mass_kg
    )
    return resolved_mass, summary.center_of_mass_m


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
    air_brake_deployment: float | None = None,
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
    fin_summary = f"Aletas ({fins.count}×) · x={fins.position_m:.3f} m{fin_mass_text}"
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
        raw_deploy = (
            air_brake_deployment
            if air_brake_deployment is not None
            else air_brake_preview_deployment
        )
        if isinstance(raw_deploy, bool) or not math.isfinite(raw_deploy):
            raise ValueError(
                f"air_brake_deployment must be a finite number, got {raw_deploy!r}"
            )
        deploy_frac = max(0.0, min(1.0, float(raw_deploy)))
        max_blade_span = max(
            0.30 * rocket.radius_m,
            min(1.15 * rocket.radius_m, math.sqrt(ab.reference_area_m2) * 0.55),
        )
        # Keep a thin flush housing band at 0% deployment so the polygon stays non-degenerate.
        flush_span = 0.02 * rocket.radius_m
        blade_span = flush_span + max_blade_span * deploy_frac
        blade_half_thick = max(0.008, min(0.020, 0.14 * rocket.radius_m))
        # Use explicit axial_position_m when defined, else fallback forward of the fin set.
        if ab.axial_position_m is not None:
            ab_x = max(0.0, ab.axial_position_m)
        else:
            ab_x = max(
                blade_half_thick,
                min(max_body_x - 0.12, max(nose_end_x + 0.12, fins.position_m - 0.25)),
            )
        ab_x0 = max(0.0, ab_x - blade_half_thick)
        ab_x1 = ab_x + blade_half_thick
        ab_summary = (
            f"Air Brake ({ab.name}) · abertura={deploy_frac * 100.0:.0f}% · "
            f"S_ref={ab.reference_area_m2:.4f} m² · taxa={ab.actuator.max_rate_per_s:.2f}/s · "
            f"x={ab_x:.3f} m"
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

    dry_mass_kg, cg_dry_m = _resolve_dry_mass_and_cg(rocket)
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

    resolved_cp_m = cp_axial_m
    if resolved_cp_m is None:
        try:
            resolved_cp_m = compute_barrowman_cp(rocket, motor).cp_axial_m
        except (ValueError, GeometryValidationError):
            resolved_cp_m = None

    if resolved_cp_m is not None and math.isfinite(resolved_cp_m):
        markers.append(
            BlueprintMarker(
                kind="cp",
                label=f"CP ({resolved_cp_m:.3f} m)",
                x_axial_m=resolved_cp_m,
            )
        )

    return RocketBlueprintGeometry(
        total_length_m=total_len,
        max_radius_m=max_rad,
        shapes=tuple(shapes),
        markers=tuple(markers),
        scale_bars_m=_compute_scale_bars(total_len),
    )


__all__ = ["build_rocket_blueprint_geometry"]
