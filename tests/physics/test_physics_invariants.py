"""High-value physical invariants and exact boundary tests for hefesto.physics."""

from __future__ import annotations

import math

import pytest

from hefesto.domain import (
    DragCurveSpec,
    FinComponent,
    FinSetSpec,
    FlightResult,
    FlightSafetyLimits,
    FlightSafetyStatus,
    GeometryValidationError,
    GrainSpec,
    MotorCasingSpec,
    MotorSpec,
    NoseConeKind,
    NoseConeSpec,
    NozzleSpec,
    PointMassComponent,
    RailButtonsSpec,
    RocketSpec,
    SafetyLimits,
    SurfaceFinish,
    TubeComponent,
)
from hefesto.physics import (
    DEFAULT_FIN_THICKNESS_M,
    GEOMETRY_TOLERANCE_M,
    InertiaContribution,
    base_drag_coefficient,
    check_case_safety_factor,
    check_peak_chamber_pressure,
    check_peak_kn,
    check_peak_mass_flux,
    check_port_to_throat_ratio,
    compute_analytical_drag_curves,
    compute_center_of_mass_m,
    compute_fin_flutter_velocity_ms,
    compute_motor_casing_dry_inertia_kg_m2,
    compute_steiner_inertia_kg_m2,
    derive_dry_mass,
    derive_rocket_structure,
    evaluate_flight_safety,
    hollow_cylinder_inertia_kg_m2,
    plume_area_fraction,
    pressure_drag_cd,
    resize_motor_casing,
    skin_friction_drag_cd,
    validate_grain_casing_dimensions,
    validate_grain_casing_fit,
)


def _minimal_motor(
    *,
    grains: tuple[GrainSpec, ...] | None = None,
    grain_separation_m: float = 0.01,
    casing_length_m: float = 0.60,
    casing_inner_radius_m: float = 0.05,
    internal_clearance_m: float = 0.04,
    exit_radius_m: float = 0.03,
) -> MotorSpec:
    resolved_grains = grains or (
        GrainSpec(length_m=0.15, outer_radius_m=0.045, inner_radius_m=0.015),
        GrainSpec(length_m=0.15, outer_radius_m=0.045, inner_radius_m=0.015),
        GrainSpec(length_m=0.15, outer_radius_m=0.045, inner_radius_m=0.020),
    )
    return MotorSpec(
        name="UnitMotor",
        grains=resolved_grains,
        grain_separation_m=grain_separation_m,
        grains_center_of_mass_m=0.30,
        propellant_name="KNSB",
        propellant_density_kg_m3=1840.0,
        nozzle=NozzleSpec(throat_radius_m=0.012, exit_radius_m=exit_radius_m),
        casing=MotorCasingSpec(
            inner_radius_m=casing_inner_radius_m,
            wall_thickness_m=0.003,
            length_m=casing_length_m,
            internal_clearance_m=internal_clearance_m,
            yield_strength_pa=145e6,
            dry_mass_kg=4.0,
            dry_inertia_kg_m2=compute_motor_casing_dry_inertia_kg_m2(
                4.0, casing_inner_radius_m, 0.003, casing_length_m
            ),
            center_of_dry_mass_m=casing_length_m / 2.0,
        ),
        burn_time_s=(0.0, 2.0),
        thrust_curve=((0.0, 0.0), (0.1, 1500.0), (1.9, 1500.0), (2.0, 0.0)),
    )


def _minimal_rocket(
    *,
    surface_finish: SurfaceFinish = SurfaceFinish.REGULAR,
    dry_mass_override_kg: float | None = None,
    ballast_pos_m: float = 0.80,
    wall_thickness_m: float = 0.002,
    exit_radius_m: float = 0.03,
    shear_modulus_pa: float | None = 4.1e9,
) -> RocketSpec:
    drag = DragCurveSpec(points=((0.0, 0.45), (2.0, 0.65)))
    return RocketSpec(
        name="UnitRocket",
        radius_m=0.06,
        center_of_mass_without_motor_m=0.90,
        inertia_kg_m2=(2.0, 2.0, 0.03),
        motor_position_m=1.50,
        dry_mass_override_kg=dry_mass_override_kg,
        surface_finish=surface_finish,
        components=(
            TubeComponent(
                name="Airframe",
                outer_radius_m=0.06,
                wall_thickness_m=wall_thickness_m,
                length_m=1.20,
                density_kg_m3=1850.0,
                position_m=0.90,
            ),
            PointMassComponent(name="Ballast", mass_kg=2.0, position_m=ballast_pos_m),
            FinComponent(
                name="Fins",
                count=4,
                shape_points_m=((0.0, 0.0), (0.05, 0.12), (0.15, 0.12), (0.20, 0.0)),
                thickness_m=DEFAULT_FIN_THICKNESS_M,
                density_kg_m3=2700.0,
                position_m=1.30,
            ),
        ),
        nose_cone=NoseConeSpec(length_m=0.30, kind=NoseConeKind.VON_KARMAN, position_m=0.0),
        fins=FinSetSpec(
            name="Fins",
            count=4,
            position_m=1.30,
            shape_points_m=((0.0, 0.0), (0.05, 0.12), (0.15, 0.12), (0.20, 0.0)),
            root_chord_m=0.20,
            tip_chord_m=0.10,
            span_m=0.12,
            thickness_m=DEFAULT_FIN_THICKNESS_M,
            shear_modulus_pa=shear_modulus_pa,
        ),
        rail_buttons=RailButtonsSpec(
            upper_button_position_m=0.70,
            lower_button_position_m=1.30,
            radius_m=0.015,
        ),
        power_off_drag=drag,
        power_on_drag=drag,
        motor=_minimal_motor(exit_radius_m=exit_radius_m),
    )


def _baseline_flight(**overrides: object) -> FlightResult:
    defaults: dict[str, object] = {
        "apogee_agl_m": 1500.0,
        "apogee_msl_m": 2000.0,
        "apogee_time_s": 18.0,
        "flight_time_s": 90.0,
        "max_speed_ms": 180.0,
        "max_mach": 0.54,
        "rail_exit_velocity_ms": 24.0,
        "min_static_margin_calibers": 2.0,
        "out_of_rail_static_margin_calibers": 2.2,
        "total_impulse_ns": 3000.0,
        "dry_mass_kg": 10.0,
        "landing_velocity_ms": 6.0,
        "total_impact_speed_ms": 6.0,
        "max_dynamic_pressure_pa": 18_000.0,
        "max_axial_acceleration_g": 10.0,
        "apogee_horizontal_speed_ms": 10.0,
        "burnout_tilt_deg": 8.0,
        "max_speed_ambient_pressure_pa": 90_000.0,
        "max_speed_sound_speed_ms": 335.0,
        "rail_exit_wind_speed_ms": 2.0,
    }
    defaults.update(overrides)
    return FlightResult.model_validate(defaults)


# ---------------------------------------------------------------------------
# 1. Structure & Inertia invariants
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("shift_m", [-1.5, -0.25, 0.0, 0.75, 2.5])
def test_steiner_parallel_axis_theorem_holds_for_arbitrary_reference_shift(shift_m: float) -> None:
    items = (
        InertiaContribution("nose", 1.2, 0.30, 0.04, 0.005),
        InertiaContribution("body", 4.5, 1.10, 0.65, 0.025),
        InertiaContribution("fins", 0.9, 2.20, 0.02, 0.040),
    )
    total_mass = sum(item.mass_kg for item in items)
    cg = compute_center_of_mass_m(items)
    it_cg, _, il_cg = compute_steiner_inertia_kg_m2(items)
    it_shifted, it_shifted_2, il_shifted = compute_steiner_inertia_kg_m2(
        items, reference_cg_m=cg + shift_m
    )

    assert it_shifted == pytest.approx(it_shifted_2, rel=1e-12)
    assert it_shifted == pytest.approx(it_cg + total_mass * shift_m**2, rel=1e-12)
    assert il_shifted == pytest.approx(il_cg, rel=1e-12)


def test_point_mass_displacement_shifts_cg_monotonically_with_exact_slope() -> None:
    positions = (0.20, 0.60, 1.00, 1.40, 1.80)
    summaries = [derive_rocket_structure(_minimal_rocket(ballast_pos_m=p)) for p in positions]
    cgs = [s.center_of_mass_m for s in summaries]
    masses = [s.dry_mass_kg for s in summaries]

    assert all(m == pytest.approx(masses[0], rel=1e-12) for m in masses)
    assert cgs == sorted(cgs)
    for (p0, cg0), (p1, cg1) in zip(
        zip(positions, cgs, strict=True),
        zip(positions[1:], cgs[1:], strict=True),
        strict=False,
    ):
        expected_delta = (2.0 / masses[0]) * (p1 - p0)
        assert (cg1 - cg0) == pytest.approx(expected_delta, rel=1e-12)


@pytest.mark.parametrize("wall_thickness_m", [1e-4, 0.002, 0.03, 0.06])
def test_structure_inertia_remains_positive_and_finite_across_wall_extremes(
    wall_thickness_m: float,
) -> None:
    summary = derive_rocket_structure(_minimal_rocket(wall_thickness_m=wall_thickness_m))
    assert summary.dry_mass_kg > 0.0 and math.isfinite(summary.dry_mass_kg)
    assert all(val > 0.0 and math.isfinite(val) for val in summary.inertia_kg_m2)
    assert summary.inertia_kg_m2[0] == pytest.approx(summary.inertia_kg_m2[1], rel=1e-12)


def test_calculated_vs_measured_dry_mass_and_inertia_invalid_inputs() -> None:
    calc_rocket = _minimal_rocket(dry_mass_override_kg=None)
    calc_mass = derive_dry_mass(calc_rocket)
    measured_rocket = _minimal_rocket(dry_mass_override_kg=calc_mass + 3.5)
    assert derive_dry_mass(measured_rocket) == pytest.approx(calc_mass + 3.5, rel=1e-12)
    assert derive_rocket_structure(measured_rocket).dry_mass_kg == pytest.approx(
        calc_mass, rel=1e-12
    )

    with pytest.raises(ValueError, match="At least one"):
        compute_center_of_mass_m(())
    with pytest.raises(ValueError, match="mass_kg"):
        compute_center_of_mass_m((InertiaContribution("bad", -1.0, 0.5, 0.0, 0.0),))
    with pytest.raises(ValueError, match="cg_m"):
        compute_center_of_mass_m((InertiaContribution("bad", 1.0, math.nan, 0.0, 0.0),))
    with pytest.raises(ValueError, match="inner_radius_m"):
        hollow_cylinder_inertia_kg_m2(1.0, outer_radius_m=0.05, inner_radius_m=0.06, length_m=0.5)
    with pytest.raises(ValueError, match="axisymmetric"):
        compute_motor_casing_dry_inertia_kg_m2(
            4.0, 0.05, 0.003, 0.6, override_inertia_kg_m2=(0.5, 0.4, 0.02)
        )


# ---------------------------------------------------------------------------
# 2. Aerodynamics invariants & invalid inputs
# ---------------------------------------------------------------------------


def test_aerodynamics_cd_finite_continuous_across_subsonic_transonic_supersonic() -> None:
    rocket = _minimal_rocket()
    grid = (0.0, 0.2, 0.5, 0.85, 0.999, 1.0, 1.001, 1.2, 2.0, 3.0)
    table = compute_analytical_drag_curves(rocket, mach_grid=grid)

    assert all(math.isfinite(cd) and cd > 0.0 for cd in table.cd_power_off)
    assert all(math.isfinite(cd) and cd > 0.0 for cd in table.cd_power_on)
    # Plume relief invariant: power_on <= power_off across all regimes.
    assert all(
        on <= off
        for off, on in zip(table.cd_power_off, table.cd_power_on, strict=True)
    )

    # Continuity of base_drag_coefficient across Mach = 1.0 (subsonic -> supersonic switch).
    cd_below = base_drag_coefficient(rocket, 1.0 - 1e-6)
    cd_at = base_drag_coefficient(rocket, 1.0)
    cd_above = base_drag_coefficient(rocket, 1.0 + 1e-6)
    assert cd_below == pytest.approx(cd_at, rel=1e-5)
    assert cd_above == pytest.approx(cd_at, rel=1e-5)

    # Oversized nozzle exit radius clamps plume_area_fraction to <= 1.0 so power_on stays > 0.
    huge_nozzle_rocket = _minimal_rocket(exit_radius_m=0.20)
    assert plume_area_fraction(huge_nozzle_rocket) == pytest.approx(1.0, rel=1e-12)
    huge_table = compute_analytical_drag_curves(huge_nozzle_rocket, mach_grid=(0.2, 1.0, 2.5))
    assert all(
        0.0 < on <= off
        for off, on in zip(huge_table.cd_power_off, huge_table.cd_power_on, strict=True)
    )


@pytest.mark.parametrize("mach", [0.3, 1.0, 2.2])
def test_surface_finish_orders_drag_across_all_flight_regimes(mach: float) -> None:
    ordered = (
        SurfaceFinish.SMOOTH,
        SurfaceFinish.REGULAR,
        SurfaceFinish.ROUGH,
        SurfaceFinish.UNFINISHED,
    )
    cds = [skin_friction_drag_cd(_minimal_rocket(surface_finish=f), mach) for f in ordered]
    assert cds == sorted(cds)
    assert cds[-1] > cds[0]


@pytest.mark.parametrize("bad_mach", [-1.0, -1e-6, math.nan, math.inf, -math.inf])
def test_aerodynamics_rejects_negative_and_non_finite_mach(bad_mach: float) -> None:
    rocket = _minimal_rocket()
    with pytest.raises(ValueError, match="mach"):
        skin_friction_drag_cd(rocket, bad_mach)
    with pytest.raises(ValueError, match="mach"):
        pressure_drag_cd(rocket, bad_mach)
    with pytest.raises(ValueError, match="mach"):
        base_drag_coefficient(rocket, bad_mach)
    with pytest.raises(ValueError, match="mach_grid"):
        compute_analytical_drag_curves(rocket, mach_grid=(0.0, bad_mach))


def test_aerodynamics_rejects_degenerate_mach_grid_and_fin_geometry() -> None:
    rocket = _minimal_rocket()
    with pytest.raises(ValueError, match="at least 2"):
        compute_analytical_drag_curves(rocket, mach_grid=(0.5,))
    with pytest.raises(ValueError, match="strictly increase"):
        compute_analytical_drag_curves(rocket, mach_grid=(0.2, 0.5, 0.5))

    flat_fin = FinComponent.model_construct(
        name="FlatFin",
        count=4,
        shape_points_m=((0.0, 0.0), (0.1, 0.0), (0.2, 0.0)),
        thickness_m=0.004,
        density_kg_m3=2700.0,
        position_m=1.3,
    )
    bad_rocket = rocket.model_copy(update={"components": (rocket.components[0], flat_fin)})
    with pytest.raises(GeometryValidationError):
        compute_analytical_drag_curves(bad_rocket, mach_grid=(0.1, 0.5))


# ---------------------------------------------------------------------------
# 3. Propulsion & Geometry exact fit boundaries
# ---------------------------------------------------------------------------


def test_grain_casing_fit_exact_boundaries_and_failure_modes() -> None:
    # 3 grains * 0.15 m + 2 * 0.01 m = 0.47 m stack length.
    grains = (
        GrainSpec(length_m=0.15, outer_radius_m=0.05, inner_radius_m=0.02),
        GrainSpec(length_m=0.15, outer_radius_m=0.05, inner_radius_m=0.02),
        GrainSpec(length_m=0.15, outer_radius_m=0.05, inner_radius_m=0.02),
    )

    # Zero axial clearance + exact radial match (r_grain == r_casing_in) passes.
    validate_grain_casing_dimensions(
        grains=grains,
        grain_separation_m=0.01,
        casing_length_m=0.47,
        casing_inner_radius_m=0.05,
        internal_clearance_m=0.0,
    )

    # Exceeding axial length by > GEOMETRY_TOLERANCE_M fails.
    with pytest.raises(GeometryValidationError, match="exceeds available casing"):
        validate_grain_casing_dimensions(
            grains=grains,
            grain_separation_m=0.01,
            casing_length_m=0.47 - (10.0 * GEOMETRY_TOLERANCE_M),
            casing_inner_radius_m=0.05,
            internal_clearance_m=0.0,
        )

    # Negative internal clearance fails.
    with pytest.raises(GeometryValidationError, match="internal_clearance_m"):
        validate_grain_casing_dimensions(
            grains=grains,
            grain_separation_m=0.01,
            casing_length_m=0.60,
            casing_inner_radius_m=0.05,
            internal_clearance_m=-1e-4,
        )

    # Internal clearance >= casing length fails.
    with pytest.raises(GeometryValidationError, match="internal_clearance_m"):
        validate_grain_casing_dimensions(
            grains=grains,
            grain_separation_m=0.01,
            casing_length_m=0.60,
            casing_inner_radius_m=0.05,
            internal_clearance_m=0.60,
        )

    # Radial overflow by > GEOMETRY_TOLERANCE_M fails.
    with pytest.raises(GeometryValidationError, match="exceeds casing inner radius"):
        validate_grain_casing_dimensions(
            grains=grains,
            grain_separation_m=0.01,
            casing_length_m=0.60,
            casing_inner_radius_m=0.05 - (10.0 * GEOMETRY_TOLERANCE_M),
            internal_clearance_m=0.04,
        )

    # MotorSpec wrapper delegates the same guard.
    overflow_motor = _minimal_motor(casing_length_m=0.45, internal_clearance_m=0.0)
    with pytest.raises(GeometryValidationError, match="exceeds available casing"):
        validate_grain_casing_fit(overflow_motor)


@pytest.mark.parametrize("mode", ["tubular_delta", "proportional"])
def test_resize_motor_casing_roundtrip_preserves_mass_and_inertia(mode: str) -> None:
    base = _minimal_motor().casing
    stretched = resize_motor_casing(
        base,
        base.length_m + 0.25,
        mode=mode,  # type: ignore[arg-type]
        material_density_kg_m3=2700.0,
    ).casing
    restored = resize_motor_casing(
        stretched,
        base.length_m,
        mode=mode,  # type: ignore[arg-type]
        material_density_kg_m3=2700.0,
    ).casing

    assert restored.length_m == pytest.approx(base.length_m, rel=1e-12)
    assert restored.dry_mass_kg == pytest.approx(base.dry_mass_kg, rel=1e-12)
    assert restored.center_of_dry_mass_m == pytest.approx(base.center_of_dry_mass_m, rel=1e-12)
    assert restored.dry_inertia_kg_m2 == pytest.approx(base.dry_inertia_kg_m2, rel=1e-12)


# ---------------------------------------------------------------------------
# 4. Motor safety & flight safety exact pass/warn/fail boundaries
# ---------------------------------------------------------------------------


def test_motor_safety_five_criteria_exact_epsilon_boundaries() -> None:
    lim = SafetyLimits()
    eps = 1e-6

    # 1. Peak chamber pressure (<= max_chamber_pressure_pa)
    assert check_peak_chamber_pressure(lim.max_chamber_pressure_pa - eps, limits=lim).passed
    assert check_peak_chamber_pressure(lim.max_chamber_pressure_pa, limits=lim).passed
    assert not check_peak_chamber_pressure(lim.max_chamber_pressure_pa + eps, limits=lim).passed

    # 2. Peak Kn (<= max_kn)
    assert check_peak_kn(lim.max_kn - eps, limits=lim).passed
    assert check_peak_kn(lim.max_kn, limits=lim).passed
    assert not check_peak_kn(lim.max_kn + eps, limits=lim).passed

    # 3. Peak mass flux (<= max_mass_flux_kg_m2_s)
    assert check_peak_mass_flux(lim.max_mass_flux_kg_m2_s - eps, limits=lim).passed
    assert check_peak_mass_flux(lim.max_mass_flux_kg_m2_s, limits=lim).passed
    assert not check_peak_mass_flux(lim.max_mass_flux_kg_m2_s + eps, limits=lim).passed

    # 4. Case safety factor (>= min_case_safety_factor): FS = yield * t / (P * r_i)
    r_i, t, yield_pa = 0.05, 0.005, 100e6
    p_exact = yield_pa * t / (lim.min_case_safety_factor * r_i)
    # Higher pressure lowers FS below limit; lower pressure raises FS above limit.
    assert check_case_safety_factor(p_exact * (1.0 - eps), r_i, t, yield_pa, limits=lim).passed
    assert check_case_safety_factor(p_exact, r_i, t, yield_pa, limits=lim).passed
    assert not check_case_safety_factor(p_exact * (1.0 + eps), r_i, t, yield_pa, limits=lim).passed

    # 5. Aft port-to-throat ratio (>= min_port_to_throat_ratio): ratio = (r_port / r_throat)^2
    r_port = 0.03
    r_throat_exact = r_port / math.sqrt(lim.min_port_to_throat_ratio)
    grain = (GrainSpec(length_m=0.15, outer_radius_m=0.05, inner_radius_m=r_port),)
    assert check_port_to_throat_ratio(grain, r_throat_exact * (1.0 - eps), limits=lim).passed
    assert check_port_to_throat_ratio(grain, r_throat_exact, limits=lim).passed
    assert not check_port_to_throat_ratio(grain, r_throat_exact * (1.0 + eps), limits=lim).passed


def test_flight_safety_exact_boundaries_for_flutter_stability_and_rail_exit() -> None:
    lim = FlightSafetyLimits()
    rocket = _minimal_rocket()
    eps = 1e-4

    # Fin flutter boundaries: fail < 1.25, warn < 1.50, pass >= 1.50
    vf = compute_fin_flutter_velocity_ms(
        root_chord_m=0.20,
        tip_chord_m=0.10,
        span_m=0.12,
        thickness_m=DEFAULT_FIN_THICKNESS_M,
        shear_modulus_pa=4.1e9,
        ambient_pressure_pa=90_000.0,
        speed_of_sound_ms=335.0,
    )
    for sf_target, expected in (
        (lim.min_flutter_safety_factor_fail - eps, FlightSafetyStatus.FAIL),
        (lim.min_flutter_safety_factor_fail + eps, FlightSafetyStatus.WARN),
        (lim.min_flutter_safety_factor_warn - eps, FlightSafetyStatus.WARN),
        (lim.min_flutter_safety_factor_warn + eps, FlightSafetyStatus.PASS),
    ):
        report = evaluate_flight_safety(
            _baseline_flight(max_speed_ms=vf / sf_target), rocket=rocket, limits=lim
        )
        chk = next(c for c in report.checks if c.key == "fin_flutter")
        assert chk.status == expected, f"Expected {expected} at SF={sf_target}"

    # Static margin boundaries: fail < 1.0, warn < 1.5, pass [1.5, 3.5], warn > 3.5
    for margin, expected in (
        (lim.min_static_margin_fail_calibers - eps, FlightSafetyStatus.FAIL),
        (lim.min_static_margin_fail_calibers + eps, FlightSafetyStatus.WARN),
        (lim.min_static_margin_warn_calibers - eps, FlightSafetyStatus.WARN),
        (lim.min_static_margin_warn_calibers + eps, FlightSafetyStatus.PASS),
        (lim.max_static_margin_warn_calibers - eps, FlightSafetyStatus.PASS),
        (lim.max_static_margin_warn_calibers + eps, FlightSafetyStatus.WARN),
    ):
        report = evaluate_flight_safety(
            _baseline_flight(out_of_rail_static_margin_calibers=margin),
            rocket=rocket,
            limits=lim,
        )
        chk = next(c for c in report.checks if c.key == "static_margin")
        assert chk.status == expected, f"Expected {expected} at margin={margin}"

    # Rail exit velocity boundaries: fail < 15.0, warn < 20.0, pass >= 20.0
    for v_rail, expected in (
        (lim.min_rail_exit_velocity_fail_ms - eps, FlightSafetyStatus.FAIL),
        (lim.min_rail_exit_velocity_fail_ms + eps, FlightSafetyStatus.WARN),
        (lim.min_rail_exit_velocity_warn_ms - eps, FlightSafetyStatus.WARN),
        (lim.min_rail_exit_velocity_warn_ms + eps, FlightSafetyStatus.PASS),
    ):
        report = evaluate_flight_safety(
            _baseline_flight(rail_exit_velocity_ms=v_rail), rocket=rocket, limits=lim
        )
        chk = next(c for c in report.checks if c.key == "rail_exit_velocity")
        assert chk.status == expected, f"Expected {expected} at v_rail={v_rail}"


@pytest.mark.parametrize(
    ("kwargs_override", "match"),
    [
        ({"root_chord_m": 0.0}, "root_chord_m"),
        ({"span_m": -0.1}, "span_m"),
        ({"thickness_m": math.nan}, "thickness_m"),
        ({"shear_modulus_pa": math.inf}, "shear_modulus_pa"),
        ({"ambient_pressure_pa": 0.0}, "ambient_pressure_pa"),
        ({"speed_of_sound_ms": -340.0}, "speed_of_sound_ms"),
        ({"tip_chord_m": -0.01}, "tip_chord_m"),
        ({"tip_chord_m": math.nan}, "tip_chord_m"),
    ],
)
def test_fin_flutter_rejects_invalid_inputs(kwargs_override: dict[str, float], match: str) -> None:
    params: dict[str, float] = {
        "root_chord_m": 0.20,
        "tip_chord_m": 0.10,
        "span_m": 0.12,
        "thickness_m": 0.004,
        "shear_modulus_pa": 4.1e9,
        "ambient_pressure_pa": 90_000.0,
        "speed_of_sound_ms": 335.0,
    }
    params.update(kwargs_override)
    with pytest.raises(ValueError, match=match):
        compute_fin_flutter_velocity_ms(**params)
