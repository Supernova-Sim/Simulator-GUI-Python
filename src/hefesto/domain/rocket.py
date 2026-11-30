"""Rocket vehicle assembly specification in nose_to_tail coordinates."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from hefesto.domain._validators import (
    require_axisymmetric_inertia,
    require_non_empty_text,
    require_xy_curve,
)
from hefesto.domain.aerodynamics import (
    DragCurveSpec,
    DragSource,
    FinSetSpec,
    NoseConeSpec,
    ParachuteSpec,
    RailButtonsSpec,
    SurfaceFinish,
)
from hefesto.domain.air_brakes import (
    AirBrakeControlSpec,
    AirBrakeHardwareSpec,
    validate_air_brake_drag_table,
)
from hefesto.domain.components import RocketComponent
from hefesto.domain.motor import MotorSpec

MassMode = Literal["calculated", "measured"]
FinGeometryMode = Literal["freeform", "trapezoidal"]


class RocketSpec(BaseModel):
    """Complete in-memory 6-DOF vehicle specification (nose_to_tail, SI units)."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    name: str
    coordinate_system: Literal["nose_to_tail"] = "nose_to_tail"
    radius_m: float = Field(gt=0.0)
    center_of_mass_without_motor_m: float = Field(gt=0.0)
    inertia_kg_m2: tuple[float, float, float]
    motor_position_m: float = Field(gt=0.0)
    components: tuple[RocketComponent, ...] = Field(min_length=1)
    dry_mass_override_kg: float | None = Field(default=None, gt=0.0)
    nose_cone: NoseConeSpec
    fins: FinSetSpec
    rail_buttons: RailButtonsSpec
    parachutes: tuple[ParachuteSpec, ...] = ()
    power_off_drag: DragCurveSpec
    power_on_drag: DragCurveSpec
    motor: MotorSpec
    drag_source: DragSource = "legacy_csv"
    surface_finish: SurfaceFinish = SurfaceFinish.REGULAR
    air_brakes: AirBrakeHardwareSpec | None = None

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        return require_non_empty_text(value, "name")

    @field_validator("inertia_kg_m2")
    @classmethod
    def _validate_inertia(
        cls, value: tuple[float, float, float]
    ) -> tuple[float, float, float]:
        return require_axisymmetric_inertia(value, "inertia_kg_m2")


class PreparedMotorBuild(BaseModel):
    """Physics-validated motor build payload ready for RocketPy SolidMotor assembly."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    motor: MotorSpec
    thrust_curve: tuple[tuple[float, float], ...]
    grain_count: int = Field(ge=1)
    effective_grain_outer_radius_m: float = Field(gt=0.0)
    effective_grain_inner_radius_m: float = Field(ge=0.0)
    effective_grain_height_m: float = Field(gt=0.0)
    geometry_validated: Literal[True] = True

    @field_validator("thrust_curve")
    @classmethod
    def _validate_thrust_curve(
        cls, value: tuple[tuple[float, float], ...]
    ) -> tuple[tuple[float, float], ...]:
        return require_xy_curve(
            value,
            x_name="time_s",
            y_name="thrust_n",
            min_points=2,
            min_x=0.0,
            min_y=0.0,
            strict_x=True,
        )

    @model_validator(mode="after")
    def _validate_effective_grain_radii(self) -> PreparedMotorBuild:
        if self.effective_grain_inner_radius_m >= self.effective_grain_outer_radius_m:
            raise ValueError(
                f"effective_grain_inner_radius_m ({self.effective_grain_inner_radius_m}) "
                f"must be < effective_grain_outer_radius_m ({self.effective_grain_outer_radius_m})"
            )
        return self


class PreparedRocketBuild(BaseModel):
    """Physics-resolved rocket build payload ready for RocketPy Rocket/Flight assembly."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    rocket: RocketSpec
    motor_build: PreparedMotorBuild
    dry_mass_kg: float = Field(gt=0.0)
    center_of_mass_without_motor_m: float = Field(gt=0.0)
    inertia_kg_m2: tuple[float, float, float]
    power_off_drag_curve: tuple[tuple[float, float], ...]
    power_on_drag_curve: tuple[tuple[float, float], ...]
    fin_geometry_mode: FinGeometryMode = "freeform"
    mass_mode: MassMode = "calculated"
    air_brakes_hardware: AirBrakeHardwareSpec | None = None
    air_brakes_control: AirBrakeControlSpec | None = None
    air_brakes_drag_table: tuple[tuple[float, float, float], ...] = ()

    @field_validator("air_brakes_drag_table")
    @classmethod
    def _validate_air_brakes_drag_table(
        cls, value: tuple[tuple[float, float, float], ...]
    ) -> tuple[tuple[float, float, float], ...]:
        if not value:
            return ()
        return validate_air_brake_drag_table(value)

    @field_validator("inertia_kg_m2")
    @classmethod
    def _validate_inertia(
        cls, value: tuple[float, float, float]
    ) -> tuple[float, float, float]:
        return require_axisymmetric_inertia(value, "inertia_kg_m2")

    @field_validator("power_off_drag_curve", "power_on_drag_curve")
    @classmethod
    def _validate_drag_curves(
        cls, value: tuple[tuple[float, float], ...]
    ) -> tuple[tuple[float, float], ...]:
        return require_xy_curve(
            value,
            x_name="mach",
            y_name="cd",
            min_points=2,
            min_x=0.0,
            min_y=0.0,
            strict_x=True,
        )


__all__ = [
    "FinGeometryMode",
    "MassMode",
    "PreparedMotorBuild",
    "PreparedRocketBuild",
    "RocketSpec",
]
