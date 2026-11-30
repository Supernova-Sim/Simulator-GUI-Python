"""Unit tests for burnout-CG air-brake axial placement, exclusion zones, and warnings."""

from __future__ import annotations

import math

import pytest

from hefesto.domain import AirBrakeHardwareSpec, PointMassComponent, TubeComponent
from hefesto.physics import analyze_air_brake_placement, derive_rocket_structure
from hefesto.services import load_rocket_spec


def _minimal_clean_rocket():
    """Return hefesto_v1 stripped of internal tubes/point masses/chutes for controlled tests."""
    base = load_rocket_spec("hefesto_v1")
    ext_only = tuple(
        c
        for c in base.components
        if (isinstance(c, TubeComponent) and c.outer_radius_m >= base.radius_m - 1e-3)
        or c.kind == "fins"
    )
    fwd_ballast = PointMassComponent(name="Forward Ballast", mass_kg=8.0, position_m=0.35)
    return base.model_copy(
        update={
            "components": (*ext_only, fwd_ballast),
            "parachutes": (),
            "air_brakes": AirBrakeHardwareSpec(
                name="CleanAB",
                reference_area_m2=0.012,
                module_length_m=0.12,
                clearance_m=0.015,
                mass_kg=0.8,
            ),
        }
    )


def test_coupled_burnout_cg_fixed_point_is_exact_when_bay_contains_cg() -> None:
    rocket = _minimal_clean_rocket()
    report = analyze_air_brake_placement(rocket, motor=rocket.motor)

    assert report.recommended_closest is not None
    rec = report.recommended_closest
    assert rec.is_valid
    assert abs(rec.offset_from_burnout_cg_m) < 1e-9
    assert math.isclose(rec.axial_position_m, rec.burnout_cg_after_m, abs_tol=1e-9)
    assert math.isclose(rec.burnout_cg_before_m, rec.burnout_cg_after_m, abs_tol=1e-9)


def test_no_double_counting_of_motor_casing_or_linked_point_mass() -> None:
    base = _minimal_clean_rocket()
    linked_pm = PointMassComponent(name="AirBrakeModule", mass_kg=0.75, position_m=1.10)
    rocket = base.model_copy(
        update={
            "components": (*base.components, linked_pm),
            "air_brakes": AirBrakeHardwareSpec(
                name="LinkedAB",
                reference_area_m2=0.012,
                module_length_m=0.12,
                clearance_m=0.015,
                mass_kg=99.0,  # Ignored when linked_point_mass_id matches
                linked_point_mass_id="AirBrakeModule",
            ),
        }
    )

    struct = derive_rocket_structure(rocket)
    m_case = rocket.motor.casing.dry_mass_kg
    x_case = rocket.motor_position_m - rocket.motor.casing.center_of_dry_mass_m
    expected_burnout_cg = (
        struct.dry_mass_kg * struct.center_of_mass_m + m_case * x_case
    ) / (struct.dry_mass_kg + m_case)

    report = analyze_air_brake_placement(rocket, motor=rocket.motor, candidate_position_m=1.10)
    assert report.effective_module_mass_kg == pytest.approx(0.75, abs=1e-12)
    assert report.burnout_cg_m == pytest.approx(expected_burnout_cg, abs=1e-12)
    assert report.current_evaluation is not None
    # Keeping the linked point mass at its original position leaves burnout CG identical.
    assert report.current_evaluation.burnout_cg_after_m == pytest.approx(
        expected_burnout_cg, abs=1e-12
    )
    # Linked point mass must not self-collide as a hard exclusion zone.
    assert not any(z.label == "AirBrakeModule" for z in report.exclusion_zones)


def test_hard_exclusion_collisions_and_no_free_bay_case() -> None:
    rocket = load_rocket_spec("hefesto_v1")
    motor_front = rocket.motor_position_m - rocket.motor.casing.length_m
    internal_coupler = next(
        c
        for c in rocket.components
        if isinstance(c, TubeComponent) and c.outer_radius_m < rocket.radius_m - 1e-3
    )
    ballast_pm = next(
        c
        for c in rocket.components
        if isinstance(c, PointMassComponent) and c.name == "Ballast Mass"
    )

    collision_stations = [
        ("nose_cone", 0.20),
        ("motor_casing", motor_front + 0.15),
        ("fin_tabs", rocket.fins.position_m + 0.05),
        ("internal_tube", internal_coupler.position_m),
        ("parachute", 0.43),
        ("point_mass", ballast_pm.position_m),
    ]
    for _reason, station_m in collision_stations:
        rep = analyze_air_brake_placement(
            rocket, motor=rocket.motor, candidate_position_m=station_m
        )
        assert rep.current_evaluation is not None
        assert not rep.current_evaluation.is_valid
        assert any("Colisão" in w or "extrapola" in w for w in rep.current_evaluation.warnings)

    # Oversized module leaves zero usable bays.
    rep_huge = analyze_air_brake_placement(
        rocket,
        motor=rocket.motor,
        module_length_m=1.20,
        clearance_m=0.05,
    )
    assert rep_huge.free_bays == ()
    assert rep_huge.recommended_closest is None
    assert rep_huge.recommended_stabilizing is None


def test_closest_vs_stabilizing_when_closest_bay_is_forward_of_burnout_cg() -> None:
    rocket = _minimal_clean_rocket()
    base_rep = analyze_air_brake_placement(rocket, motor=rocket.motor)
    cg = base_rep.burnout_cg_m

    # Block a narrow band spanning CG so the forward bay is closer to CG than the aft bay
    # (which sits between the block and motor casing front).
    extra = (("Bloco Central", cg - 0.04, cg + 0.12),)
    rep = analyze_air_brake_placement(rocket, motor=rocket.motor, extra_exclusions=extra)

    assert rep.recommended_closest is not None
    assert rep.recommended_stabilizing is not None
    assert rep.recommended_closest.offset_from_burnout_cg_m < 0.0
    assert rep.recommended_stabilizing.offset_from_burnout_cg_m >= 0.0
    assert rep.recommended_closest.axial_position_m < rep.recommended_stabilizing.axial_position_m


def test_placement_warnings_forward_cg_fin_wake_rail_button_and_low_sm() -> None:
    rocket = _minimal_clean_rocket()
    d_ref = 2.0 * rocket.radius_m

    # 1. Forward of burnout CG warning.
    rep_fwd = analyze_air_brake_placement(rocket, motor=rocket.motor, candidate_position_m=0.70)
    assert rep_fwd.current_evaluation is not None
    assert any("à frente do CG" in w for w in rep_fwd.current_evaluation.warnings)

    # 2. Fin wake proximity warning (< 2 cal ahead of fin LE).
    near_fin_x = rocket.fins.position_m - 0.5 * d_ref
    rep_wake = analyze_air_brake_placement(
        rocket, motor=rocket.motor, candidate_position_m=near_fin_x
    )
    assert rep_wake.current_evaluation is not None
    assert any("esteira" in w for w in rep_wake.current_evaluation.warnings)

    # 3. Advisory rail button interference warning.
    rb_x = rocket.rail_buttons.upper_button_position_m
    rep_rb = analyze_air_brake_placement(rocket, motor=rocket.motor, candidate_position_m=rb_x)
    assert rep_rb.current_evaluation is not None
    assert any("Interferência radial" in w for w in rep_rb.current_evaluation.warnings)

    # 4. Low loaded static margin warning (< 1.5 cal) via small forward-shifted fins.
    small_fins = rocket.fins.model_copy(
        update={
            "position_m": 1.65,
            "shape_points_m": ((0.0, 0.0), (0.04, 0.05), (0.10, 0.05), (0.10, 0.0)),
        }
    )
    rep_sm = analyze_air_brake_placement(
        rocket.model_copy(update={"fins": small_fins}),
        motor=rocket.motor,
        candidate_position_m=1.20,
    )
    assert rep_sm.current_evaluation is not None
    assert any("Margem estática carregada baixa" in w for w in rep_sm.current_evaluation.warnings)
