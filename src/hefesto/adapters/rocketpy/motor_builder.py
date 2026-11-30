"""RocketPy SolidMotor builder consuming a physics-validated PreparedMotorBuild DTO."""

from __future__ import annotations

from typing import Final

from rocketpy import SolidMotor

from hefesto.domain import GeometryValidationError, GrainInhibition, PreparedMotorBuild

_MOTOR_COORDINATE_SYSTEM: Final[str] = "nozzle_to_combustion_chamber"


def build_solid_motor(prepared: PreparedMotorBuild) -> SolidMotor:
    """Construct a RocketPy SolidMotor in SI from a physics-validated PreparedMotorBuild."""
    motor = prepared.motor
    if motor.coordinate_system != _MOTOR_COORDINATE_SYSTEM:
        raise GeometryValidationError(
            f"Motor coordinate_system must be {_MOTOR_COORDINATE_SYSTEM!r}, "
            f"got {motor.coordinate_system!r}"
        )
    if not prepared.geometry_validated:
        raise GeometryValidationError("PreparedMotorBuild must carry geometry_validated=True")

    return SolidMotor(
        thrust_source=list(prepared.thrust_curve),
        dry_mass=motor.casing.dry_mass_kg,
        dry_inertia=motor.casing.dry_inertia_kg_m2,
        nozzle_radius=motor.nozzle.exit_radius_m,
        grain_number=prepared.grain_count,
        grain_density=motor.propellant_density_kg_m3,
        grain_outer_radius=prepared.effective_grain_outer_radius_m,
        grain_initial_inner_radius=prepared.effective_grain_inner_radius_m,
        grain_initial_height=prepared.effective_grain_height_m,
        grain_separation=motor.grain_separation_m,
        grains_center_of_mass_position=motor.grains_center_of_mass_m,
        center_of_dry_mass_position=motor.casing.center_of_dry_mass_m,
        nozzle_position=motor.nozzle.position_m,
        burn_time=motor.burn_time_s,
        throat_radius=motor.nozzle.throat_radius_m,
        interpolation_method=motor.interpolation_method.value,
        coordinate_system_orientation=_MOTOR_COORDINATE_SYSTEM,
        only_radial_burn=all(
            grain.inhibited_ends == GrainInhibition.BOTH for grain in motor.grains
        ),
    )


__all__ = [
    "build_solid_motor",
]
