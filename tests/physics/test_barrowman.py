"""Unit tests for analytical subsonic Barrowman CP and static stability margin."""

from __future__ import annotations

import math

import pytest

from hefesto.domain import FinSetSpec, NoseConeKind
from hefesto.physics import compute_barrowman_cp, trapezoidal_fin_points_m
from hefesto.services import load_rocket_spec


@pytest.mark.parametrize(
    ("kind", "power", "expected_frac", "tol"),
    [
        (NoseConeKind.CONICAL, None, 2.0 / 3.0, 0.005),
        (NoseConeKind.POWERSERIES, 0.5, 0.500, 0.005),
        (NoseConeKind.OGIVE, None, 0.466, 0.012),
        (NoseConeKind.VON_KARMAN, None, 0.500, 0.005),
    ],
)
def test_barrowman_nose_cone_cp_matches_analytical_solutions(
    kind: NoseConeKind,
    power: float | None,
    expected_frac: float,
    tol: float,
) -> None:
    rocket = load_rocket_spec("hefesto_v1")
    nose = rocket.nose_cone.model_copy(
        update={
            "kind": kind,
            "power": power,
            "position_m": 0.0,
            "length_m": 0.45,
        }
    )
    est = compute_barrowman_cp(rocket.model_copy(update={"nose_cone": nose}), motor=rocket.motor)
    assert est.cn_alpha_nose == pytest.approx(2.0, rel=1e-6)
    assert est.cp_nose_m / nose.length_m == pytest.approx(expected_frac, abs=tol)


def test_barrowman_trapezoidal_and_freeform_fin_parity() -> None:
    rocket = load_rocket_spec("hefesto_v1")
    root_c = 0.22
    tip_c = 0.10
    span = 0.14
    sweep = 0.08
    poly = trapezoidal_fin_points_m(root_c, tip_c, sweep, span)

    fins_trap = FinSetSpec(
        name="Trap",
        count=4,
        position_m=2.50,
        shape_points_m=poly,
        root_chord_m=root_c,
        tip_chord_m=tip_c,
        span_m=span,
        sweep_length_m=sweep,
    )
    fins_free = FinSetSpec(
        name="Free",
        count=4,
        position_m=2.50,
        shape_points_m=poly,
    )

    est_trap = compute_barrowman_cp(
        rocket.model_copy(update={"fins": fins_trap}), motor=rocket.motor
    )
    est_free = compute_barrowman_cp(
        rocket.model_copy(update={"fins": fins_free}), motor=rocket.motor
    )

    assert est_free.cn_alpha_fins == pytest.approx(est_trap.cn_alpha_fins, rel=1e-3)
    assert est_free.cp_fins_m == pytest.approx(est_trap.cp_fins_m, abs=1e-3)
    assert est_free.cp_axial_m == pytest.approx(est_trap.cp_axial_m, abs=1e-3)


def test_barrowman_cp_shifts_aft_with_fin_position_and_span_and_hefesto_is_stable() -> None:
    rocket = load_rocket_spec("hefesto_v1")
    est_base = compute_barrowman_cp(rocket, motor=rocket.motor)

    assert est_base.cp_axial_m > est_base.cg_dry_m
    assert est_base.cg_loaded_m is not None
    assert est_base.static_margin_dry_cal > 0.0
    assert est_base.static_margin_loaded_cal is not None
    assert est_base.static_margin_loaded_cal > 0.0
    assert math.isclose(est_base.reference_diameter_m, 2.0 * rocket.radius_m, rel_tol=1e-12)

    # Moving fins aft shifts CP aft.
    fins_aft = rocket.fins.model_copy(update={"position_m": rocket.fins.position_m + 0.15})
    est_aft = compute_barrowman_cp(rocket.model_copy(update={"fins": fins_aft}), motor=rocket.motor)
    assert est_aft.cp_axial_m > est_base.cp_axial_m

    # Increasing fin span increases fin C_N_alpha and shifts CP aft.
    bigger_pts = tuple((x, y * 1.25) for x, y in rocket.fins.shape_points_m)
    fins_big = rocket.fins.model_copy(update={"shape_points_m": bigger_pts})
    est_big = compute_barrowman_cp(rocket.model_copy(update={"fins": fins_big}), motor=rocket.motor)
    assert est_big.cn_alpha_fins > est_base.cn_alpha_fins
    assert est_big.cp_axial_m > est_base.cp_axial_m

    # Without motor, loaded fields are None.
    est_no_motor = compute_barrowman_cp(rocket, motor=None)
    assert est_no_motor.cg_loaded_m is None
    assert est_no_motor.static_margin_loaded_cal is None
