"""Focused tests for pure grain geometry derivation in hefesto.physics.geometry."""

from __future__ import annotations

import math

import pytest

from hefesto.domain import GeometryValidationError, GrainSpec
from hefesto.physics.geometry import (
    EffectiveGrainGeometry,
    derive_effective_grain_geometry,
    hollow_cylinder_volume_m3,
)


def _reference_non_uniform_geometry(
    grains: tuple[GrainSpec, ...],
    grain_separation_m: float,
) -> tuple[float, float, float, float, float, float]:
    """Compute reference volume-equivalent grain dimensions without uniform shortcuts."""
    total_length = sum(g.length_m for g in grains)
    stack_length = total_length + (len(grains) - 1) * grain_separation_m
    total_volume = sum(
        math.pi * (g.outer_radius_m**2 - g.inner_radius_m**2) * g.length_m for g in grains
    )
    eff_height = total_length / len(grains)
    eff_outer = sum(g.outer_radius_m * g.length_m for g in grains) / total_length
    inner_sq = max(0.0, eff_outer**2 - total_volume / (math.pi * total_length))
    eff_inner = math.sqrt(inner_sq)
    return total_length, stack_length, total_volume, eff_height, eff_outer, eff_inner


@pytest.mark.parametrize(
    ("grain_count", "outer_radius_m", "inner_radius_m", "length_m", "grain_separation_m"),
    [
        (1, 0.049345, 0.0195, 0.16, 0.0),
        (3, 0.049345, 0.02, 0.16, 0.005),
        (6, 0.049345, 0.02, 0.16, 0.01),
        (7, 0.037, 0.0, 0.11, 0.002),
    ],
)
def test_derive_effective_grain_geometry_uniform_preserves_exact_dimensions(
    grain_count: int,
    outer_radius_m: float,
    inner_radius_m: float,
    length_m: float,
    grain_separation_m: float,
) -> None:
    grains = tuple(
        GrainSpec(
            outer_radius_m=outer_radius_m,
            inner_radius_m=inner_radius_m,
            length_m=length_m,
        )
        for _ in range(grain_count)
    )

    result = derive_effective_grain_geometry(grains, grain_separation_m=grain_separation_m)

    assert isinstance(result, EffectiveGrainGeometry)
    assert result.grain_count == grain_count
    assert result.effective_height_m == length_m
    assert result.effective_outer_radius_m == outer_radius_m
    assert result.effective_inner_radius_m == inner_radius_m
    expected_volume = grain_count * hollow_cylinder_volume_m3(
        outer_radius_m, inner_radius_m, length_m
    )
    assert result.total_volume_m3 == pytest.approx(expected_volume, rel=1e-14, abs=0.0)
    assert result.stack_length_m == pytest.approx(
        grain_count * length_m + (grain_count - 1) * grain_separation_m,
        rel=1e-14,
        abs=0.0,
    )


@pytest.mark.parametrize(
    ("grains", "grain_separation_m"),
    [
        # Varying inner radii (Medusa-like stepped core).
        (
            (
                GrainSpec(outer_radius_m=0.049345, inner_radius_m=0.0195, length_m=0.16),
                GrainSpec(outer_radius_m=0.049345, inner_radius_m=0.0195, length_m=0.16),
                GrainSpec(outer_radius_m=0.049345, inner_radius_m=0.0270, length_m=0.16),
            ),
            0.01,
        ),
        # Varying outer radii with equal lengths and inner radii.
        (
            (
                GrainSpec(outer_radius_m=0.045, inner_radius_m=0.015, length_m=0.12),
                GrainSpec(outer_radius_m=0.050, inner_radius_m=0.015, length_m=0.12),
            ),
            0.004,
        ),
        # Varying lengths with identical radii.
        (
            (
                GrainSpec(outer_radius_m=0.048, inner_radius_m=0.018, length_m=0.10),
                GrainSpec(outer_radius_m=0.048, inner_radius_m=0.018, length_m=0.20),
            ),
            0.005,
        ),
        # All three dimensions varying simultaneously.
        (
            (
                GrainSpec(outer_radius_m=0.044, inner_radius_m=0.012, length_m=0.11),
                GrainSpec(outer_radius_m=0.049, inner_radius_m=0.019, length_m=0.17),
                GrainSpec(outer_radius_m=0.052, inner_radius_m=0.023, length_m=0.14),
            ),
            0.008,
        ),
    ],
)
def test_derive_effective_grain_geometry_non_uniform_matches_reference(
    grains: tuple[GrainSpec, ...],
    grain_separation_m: float,
) -> None:
    result = derive_effective_grain_geometry(grains, grain_separation_m=grain_separation_m)
    (
        ref_total_length,
        ref_stack_length,
        ref_total_volume,
        ref_height,
        ref_outer,
        ref_inner,
    ) = _reference_non_uniform_geometry(grains, grain_separation_m)

    assert result.grain_count == len(grains)
    assert result.total_propellant_length_m == pytest.approx(ref_total_length, rel=1e-14, abs=0.0)
    assert result.stack_length_m == pytest.approx(ref_stack_length, rel=1e-14, abs=0.0)
    assert result.total_volume_m3 == pytest.approx(ref_total_volume, rel=1e-14, abs=0.0)
    assert result.effective_height_m == pytest.approx(ref_height, rel=1e-14, abs=0.0)
    assert result.effective_outer_radius_m == pytest.approx(ref_outer, rel=1e-14, abs=0.0)
    assert result.effective_inner_radius_m == pytest.approx(ref_inner, rel=1e-14, abs=0.0)
    # Volume conservation invariant of the equivalent hollow cylinder.
    reconstructed_volume = (
        result.grain_count
        * hollow_cylinder_volume_m3(
            result.effective_outer_radius_m,
            result.effective_inner_radius_m,
            result.effective_height_m,
        )
    )
    assert reconstructed_volume == pytest.approx(ref_total_volume, rel=1e-13, abs=0.0)


@pytest.mark.parametrize("varying_field", ["length_m", "outer_radius_m", "inner_radius_m"])
def test_derive_effective_grain_geometry_1e9_variation_triggers_non_uniform_branch(
    varying_field: str,
) -> None:
    base = GrainSpec(outer_radius_m=0.05, inner_radius_m=0.02, length_m=0.15)
    delta = 1e-9
    perturbed_kwargs = {
        "outer_radius_m": base.outer_radius_m,
        "inner_radius_m": base.inner_radius_m,
        "length_m": base.length_m,
    }
    perturbed_kwargs[varying_field] += delta
    perturbed = GrainSpec(**perturbed_kwargs)
    grains = (base, perturbed)

    result = derive_effective_grain_geometry(grains, grain_separation_m=0.0)
    _, _, _, ref_height, ref_outer, ref_inner = _reference_non_uniform_geometry(grains, 0.0)

    if varying_field == "length_m":
        assert result.effective_height_m != base.length_m
        assert result.effective_height_m == pytest.approx(ref_height, rel=0.0, abs=1e-16)
    elif varying_field == "outer_radius_m":
        assert result.effective_outer_radius_m != base.outer_radius_m
        assert result.effective_outer_radius_m == pytest.approx(ref_outer, rel=0.0, abs=1e-16)
    else:
        assert result.effective_inner_radius_m != base.inner_radius_m
        assert result.effective_inner_radius_m == pytest.approx(ref_inner, rel=0.0, abs=1e-16)


def test_derive_effective_grain_geometry_empty_grains_raises() -> None:
    with pytest.raises(GeometryValidationError, match="At least one propellant grain"):
        derive_effective_grain_geometry([])


@pytest.mark.parametrize(
    ("outer_radius_m", "inner_radius_m", "length_m", "grain_separation_m", "expected_match"),
    [
        (0.05, 0.02, 0.0, 0.0, "grain.length_m"),
        (0.05, 0.02, -0.1, 0.0, "grain.length_m"),
        (0.0, 0.0, 0.1, 0.0, "grain.outer_radius_m"),
        (0.05, -0.01, 0.1, 0.0, "grain.inner_radius_m"),
        (0.05, 0.05, 0.1, 0.0, "must be <"),
        (0.05, 0.06, 0.1, 0.0, "must be <"),
        (math.nan, 0.02, 0.1, 0.0, "must be finite"),
        (0.05, 0.02, 0.1, -0.001, "grain_separation_m"),
        (0.05, 0.02, 0.1, math.inf, "grain_separation_m"),
    ],
)
def test_derive_effective_grain_geometry_invalid_dimensions_raise(
    outer_radius_m: float,
    inner_radius_m: float,
    length_m: float,
    grain_separation_m: float,
    expected_match: str,
) -> None:
    invalid_grain = GrainSpec.model_construct(
        outer_radius_m=outer_radius_m,
        inner_radius_m=inner_radius_m,
        length_m=length_m,
    )
    with pytest.raises(GeometryValidationError, match=expected_match):
        derive_effective_grain_geometry([invalid_grain], grain_separation_m=grain_separation_m)
