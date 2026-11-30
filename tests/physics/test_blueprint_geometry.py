"""Unit tests for pure parametric 2D rocket blueprint geometry calculations."""

from __future__ import annotations

import math

import pytest

from hefesto.domain import (
    AirBrakeHardwareSpec,
    NoseConeKind,
)
from hefesto.physics import build_rocket_blueprint_geometry, derive_rocket_structure
from hefesto.services import load_rocket_spec


def test_blueprint_coordinates_are_finite_and_within_total_length() -> None:
    rocket = load_rocket_spec("hefesto_v1")
    geom = build_rocket_blueprint_geometry(rocket, motor=rocket.motor)

    assert geom.total_length_m > 0.0
    assert geom.max_radius_m >= rocket.radius_m
    assert geom.scale_bars_m[0] == 0.0
    assert math.isclose(geom.scale_bars_m[-1], geom.total_length_m, abs_tol=1e-5)

    for shape in geom.shapes:
        assert len(shape.points_m) >= 3
        for x_m, y_m in shape.points_m:
            assert math.isfinite(x_m)
            assert math.isfinite(y_m)
            assert -1e-9 <= x_m <= geom.total_length_m + 1e-9
            assert abs(y_m) <= geom.max_radius_m + 1e-9


@pytest.mark.parametrize(
    "nose_kind",
    [
        NoseConeKind.LV_HAACK,
        NoseConeKind.CONICAL,
        NoseConeKind.OGIVE,
        NoseConeKind.VON_KARMAN,
        NoseConeKind.POWERSERIES,
    ],
)
def test_external_contour_is_symmetric_across_centerline(nose_kind: NoseConeKind) -> None:
    rocket = load_rocket_spec("hefesto_v1")
    nose = rocket.nose_cone.model_copy(
        update={
            "kind": nose_kind,
            "power": 0.65 if nose_kind == NoseConeKind.POWERSERIES else None,
        }
    )
    geom = build_rocket_blueprint_geometry(
        rocket.model_copy(update={"nose_cone": nose}),
        motor=rocket.motor,
    )

    # Nose cone polygon must be symmetric in +y / -y
    nose_shape = next(s for s in geom.shapes if s.component_kind == "nose_cone")
    upper_ys = sorted(round(y, 6) for _, y in nose_shape.points_m if y > 1e-9)
    lower_ys = sorted(round(-y, 6) for _, y in nose_shape.points_m if y < -1e-9)
    assert upper_ys == lower_ys

    # External body tubes must be symmetric in +y / -y
    ext_tubes = [
        s for s in geom.shapes if s.component_kind == "body_tube" and s.layer == "external"
    ]
    assert ext_tubes
    for tube in ext_tubes:
        ys = [y for _, y in tube.points_m]
        assert math.isclose(max(ys), -min(ys), abs_tol=1e-9)

    # Fin set must have mirrored upper (+y) and lower (-y) polygons
    fins = [s for s in geom.shapes if s.component_kind == "fin_set"]
    assert len(fins) == 2
    upper_fin = [(round(x, 6), round(y, 6)) for x, y in fins[0].points_m]
    lower_fin_mirrored = [(round(x, 6), round(-y, 6)) for x, y in fins[1].points_m]
    assert upper_fin == lower_fin_mirrored


def test_motor_coordinate_conversion_shifts_grains_and_loaded_cg_aft() -> None:
    rocket = load_rocket_spec("hefesto_v1")
    shift_m = 0.20
    rocket_shifted = rocket.model_copy(
        update={"motor_position_m": rocket.motor_position_m + shift_m}
    )

    geom_base = build_rocket_blueprint_geometry(rocket, motor=rocket.motor)
    geom_shifted = build_rocket_blueprint_geometry(rocket_shifted, motor=rocket_shifted.motor)

    grains_base = [s for s in geom_base.shapes if s.component_kind == "propellant_grain"]
    grains_shifted = [s for s in geom_shifted.shapes if s.component_kind == "propellant_grain"]
    assert len(grains_base) == 2 * len(rocket.motor.grains)
    assert len(grains_shifted) == len(grains_base)

    # Every grain shifts in +x by exactly shift_m
    for g_base, g_shift in zip(grains_base, grains_shifted, strict=True):
        base_min_x = min(x for x, _ in g_base.points_m)
        shift_min_x = min(x for x, _ in g_shift.points_m)
        assert math.isclose(shift_min_x - base_min_x, shift_m, abs_tol=1e-6)

    # Dry CG matches physics.structure exactly and stays invariant; loaded CG shifts aft (+x)
    dry_cg_expected = derive_rocket_structure(rocket).center_of_mass_m
    cg_dry_base = next(m.x_axial_m for m in geom_base.markers if m.kind == "cg_dry")
    cg_dry_shift = next(m.x_axial_m for m in geom_shifted.markers if m.kind == "cg_dry")
    cg_loaded_base = next(m.x_axial_m for m in geom_base.markers if m.kind == "cg_loaded")
    cg_loaded_shift = next(m.x_axial_m for m in geom_shifted.markers if m.kind == "cg_loaded")

    assert math.isclose(cg_dry_base, dry_cg_expected, abs_tol=1e-9)
    assert math.isclose(cg_dry_shift, dry_cg_expected, abs_tol=1e-9)
    assert cg_loaded_shift > cg_loaded_base


def test_blueprint_cg_dry_matches_structure_within_1e_12() -> None:
    rocket = load_rocket_spec("hefesto_v1")
    expected_cg_dry = derive_rocket_structure(rocket).center_of_mass_m
    geom = build_rocket_blueprint_geometry(rocket, motor=rocket.motor)
    cg_dry = next(m.x_axial_m for m in geom.markers if m.kind == "cg_dry")
    assert cg_dry == pytest.approx(expected_cg_dry, abs=1e-12)


def test_blueprint_air_brake_deployment_scales_blade_radial_projection() -> None:
    rocket = load_rocket_spec("hefesto_v1").model_copy(
        update={"air_brakes": AirBrakeHardwareSpec(name="TestAB", reference_area_m2=0.012)}
    )
    max_ys: list[float] = []
    for deploy in (0.0, 0.5, 1.0):
        geom = build_rocket_blueprint_geometry(
            rocket,
            motor=rocket.motor,
            air_brake_deployment=deploy,
        )
        ab_shapes = [s for s in geom.shapes if s.component_kind == "air_brake"]
        assert len(ab_shapes) == 2
        max_ys.append(max(abs(y) for s in ab_shapes for _, y in s.points_m))

    assert max_ys[0] < max_ys[1] < max_ys[2]
    assert max_ys[0] > rocket.radius_m
    assert math.isclose(
        max_ys[1] - max_ys[0],
        0.5 * (max_ys[2] - max_ys[0]),
        rel_tol=1e-9,
    )


def test_air_brake_shape_included_only_when_installed_and_no_motor_omits_loaded_cg() -> None:
    rocket_plain = load_rocket_spec("hefesto_v1")
    geom_plain = build_rocket_blueprint_geometry(rocket_plain, motor=None)
    assert not any(s.component_kind == "air_brake" for s in geom_plain.shapes)
    assert not any(s.component_kind == "motor_casing" for s in geom_plain.shapes)
    assert not any(s.component_kind == "propellant_grain" for s in geom_plain.shapes)
    assert [m.kind for m in geom_plain.markers] == ["cg_dry"]

    rocket_with_ab = rocket_plain.model_copy(
        update={"air_brakes": AirBrakeHardwareSpec(name="TestAB", reference_area_m2=0.012)}
    )
    geom_ab = build_rocket_blueprint_geometry(
        rocket_with_ab,
        motor=rocket_with_ab.motor,
        cp_axial_m=2.05,
    )
    ab_shapes = [s for s in geom_ab.shapes if s.component_kind == "air_brake"]
    assert len(ab_shapes) == 2
    assert all(s.layer == "control" for s in ab_shapes)
    assert {m.kind for m in geom_ab.markers} == {"cg_dry", "cg_loaded", "cp"}
