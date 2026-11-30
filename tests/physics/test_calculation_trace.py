"""Unit tests for opt-in CalculationTrace instrumentation and FlightResult time sampling."""

from __future__ import annotations

import math

import pytest

from hefesto.domain import (
    FlightResult,
    SafetyLimits,
    TraceCollector,
)
from hefesto.physics import (
    compute_analytical_drag_curves,
    compute_center_of_mass_m,
    compute_steiner_inertia_kg_m2,
    derive_effective_grain_geometry,
    derive_rocket_structure,
    evaluate_flight_safety,
    evaluate_safety_metrics,
    sample_flight_state_at_time,
    validate_grain_casing_fit,
)
from hefesto.services import load_rocket_spec


def _synthetic_flight() -> FlightResult:
    return FlightResult(
        apogee_agl_m=1200.0,
        apogee_msl_m=1500.0,
        apogee_time_s=15.0,
        flight_time_s=60.0,
        max_speed_ms=220.0,
        max_mach=0.65,
        rail_exit_velocity_ms=25.0,
        min_static_margin_calibers=1.8,
        out_of_rail_static_margin_calibers=2.0,
        total_impulse_ns=5000.0,
        dry_mass_kg=10.0,
        max_dynamic_pressure_pa=25000.0,
        max_axial_acceleration_g=10.0,
        max_speed_ambient_pressure_pa=95000.0,
        max_speed_sound_speed_ms=335.0,
        altitude_agl_series=((0.0, 0.0), (10.0, 1000.0), (20.0, 1200.0)),
        vertical_velocity_series=((0.0, 0.0), (10.0, 100.0), (20.0, 0.0)),
        speed_series=((0.0, 0.0), (10.0, 110.0), (20.0, 10.0)),
        mach_series=((0.0, 0.0), (10.0, 0.32), (20.0, 0.03)),
        acceleration_series=((0.0, 80.0), (10.0, -10.0), (20.0, -9.8)),
        air_brake_time_s=(0.0, 5.0, 10.0, 20.0),
        air_brake_commanded_deployment=(0.0, 0.0, 0.8, 0.0),
        air_brake_actual_deployment=(0.0, 0.0, 0.6, 0.2),
        air_brake_cd=(0.0, 0.0, 0.72, 0.24),
    )


def test_trace_none_vs_collector_is_bit_identical_across_physics() -> None:
    rocket = load_rocket_spec("hefesto_v1")
    motor = rocket.motor
    collector = TraceCollector(mode="simulation")

    # 1. Geometry
    validate_grain_casing_fit(motor, trace=None)
    validate_grain_casing_fit(motor, trace=collector)
    eff_plain = derive_effective_grain_geometry(motor.grains, motor.grain_separation_m)
    eff_traced = derive_effective_grain_geometry(
        motor.grains, motor.grain_separation_m, trace=collector
    )
    assert eff_plain == eff_traced

    # 2. Structure & Inertia
    struct_plain = derive_rocket_structure(rocket)
    struct_traced = derive_rocket_structure(rocket, trace=collector)
    assert struct_plain == struct_traced

    contribs = [item.to_inertia_contribution() for item in struct_plain.components]
    assert compute_center_of_mass_m(contribs) == compute_center_of_mass_m(
        contribs, trace=TraceCollector()
    )
    assert compute_steiner_inertia_kg_m2(contribs) == compute_steiner_inertia_kg_m2(
        contribs, trace=TraceCollector()
    )

    # 3. Aerodynamics
    drag_plain = compute_analytical_drag_curves(rocket)
    drag_traced = compute_analytical_drag_curves(rocket, trace=collector)
    assert drag_plain == drag_traced

    # 4. Motor & Flight Safety
    safety_plain = evaluate_safety_metrics(
        peak_chamber_pressure_pa=3.5e6,
        peak_kn=220.0,
        peak_mass_flux_kg_m2_s=500.0,
        grains=motor.grains,
        throat_radius_m=motor.nozzle.throat_radius_m,
        casing=motor.casing,
        limits=SafetyLimits(),
    )
    safety_traced = evaluate_safety_metrics(
        peak_chamber_pressure_pa=3.5e6,
        peak_kn=220.0,
        peak_mass_flux_kg_m2_s=500.0,
        grains=motor.grains,
        throat_radius_m=motor.nozzle.throat_radius_m,
        casing=motor.casing,
        limits=SafetyLimits(),
        trace=collector,
    )
    assert safety_plain == safety_traced

    flight = _synthetic_flight()
    fs_plain = evaluate_flight_safety(flight, rocket=rocket, motor=motor, motor_safety=safety_plain)
    fs_traced = evaluate_flight_safety(
        flight,
        rocket=rocket,
        motor=motor,
        motor_safety=safety_traced,
        trace=collector,
    )
    assert fs_plain == fs_traced

    # 5. Recorded TraceStep values match real physics return values
    trace = collector.build()
    steps_by_id = {step.step_id: step for stage in trace.stages for step in stage.steps}
    assert steps_by_id["motor.propellant_volume"].value == eff_plain.total_volume_m3
    assert steps_by_id["motor.effective_grain_height"].value == eff_plain.effective_height_m
    assert steps_by_id["structure.dry_mass"].value == struct_plain.dry_mass_kg
    assert steps_by_id["structure.cg_dry"].value == struct_plain.center_of_mass_m
    assert steps_by_id["structure.i_transverse"].value == struct_plain.i_transverse_kg_m2
    assert steps_by_id["structure.i_longitudinal"].value == struct_plain.i_longitudinal_kg_m2
    assert steps_by_id["safety.flight.static_margin"].value == pytest.approx(2.0)
    assert steps_by_id["safety.flight.rail_exit_velocity"].value == pytest.approx(25.0)


def test_sample_flight_state_at_time_interpolates_clamps_and_handles_empty() -> None:
    flight = _synthetic_flight()

    mid = sample_flight_state_at_time(flight, 5.0)
    assert mid.time_s == pytest.approx(5.0)
    assert mid.altitude_agl_m == pytest.approx(500.0)
    assert mid.vertical_speed_m_s == pytest.approx(50.0)
    assert mid.speed_m_s == pytest.approx(55.0)
    assert mid.mach == pytest.approx(0.16)
    assert mid.acceleration_m_s2 == pytest.approx(35.0)
    assert mid.air_brake_commanded == pytest.approx(0.0)
    assert mid.air_brake_actual == pytest.approx(0.0)

    mid_ab = sample_flight_state_at_time(flight, 15.0)
    assert mid_ab.altitude_agl_m == pytest.approx(1100.0)
    assert mid_ab.air_brake_commanded == pytest.approx(0.4)
    assert mid_ab.air_brake_actual == pytest.approx(0.4)
    assert mid_ab.air_brake_cd == pytest.approx(0.48)

    # Clamping outside [t_min, t_max]
    lo = sample_flight_state_at_time(flight, -5.0)
    assert lo.time_s == pytest.approx(0.0)
    assert lo.altitude_agl_m == pytest.approx(0.0)
    hi = sample_flight_state_at_time(flight, 999.0)
    assert hi.time_s == pytest.approx(20.0)
    assert hi.altitude_agl_m == pytest.approx(1200.0)

    # Resilience to empty series
    empty_flight = FlightResult(
        apogee_agl_m=100.0,
        apogee_msl_m=100.0,
        apogee_time_s=5.0,
        flight_time_s=12.0,
        max_speed_ms=50.0,
        max_mach=0.15,
        rail_exit_velocity_ms=20.0,
        min_static_margin_calibers=1.5,
        total_impulse_ns=500.0,
        dry_mass_kg=5.0,
    )
    snap = sample_flight_state_at_time(empty_flight, 4.0)
    assert snap.time_s == pytest.approx(4.0)
    assert math.isfinite(snap.altitude_agl_m)
    assert snap.mach is None
    assert snap.air_brake_actual is None
