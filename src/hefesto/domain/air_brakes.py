"""Air brakes hardware, control strategies, and controller protocol contracts."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Annotated, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from hefesto.domain._validators import require_non_empty_text, require_relative_asset

_GRID_BOUNDARY_TOL = 1e-9


def validate_air_brake_drag_table(
    points: tuple[tuple[float, float, float], ...],
) -> tuple[tuple[float, float, float], ...]:
    """Validate a 2D (deployment_level, mach, cd) lookup table for RocketPy AirBrakes."""
    if not points:
        raise ValueError("Air brake drag table must not be empty")

    seen_pairs: set[tuple[float, float]] = set()
    mach_by_deploy: dict[float, list[float]] = {}

    for idx, (deploy, mach, cd) in enumerate(points):
        if not (math.isfinite(deploy) and math.isfinite(mach) and math.isfinite(cd)):
            raise ValueError(
                f"Air brake drag table row [{idx}] contains non-finite values: "
                f"{(deploy, mach, cd)!r}"
            )
        if deploy < 0.0 or deploy > 1.0:
            raise ValueError(
                f"Air brake drag table row [{idx}] deployment_level must be in [0, 1], "
                f"got {deploy!r}"
            )
        if mach < 0.0:
            raise ValueError(
                f"Air brake drag table row [{idx}] mach must be >= 0, got {mach!r}"
            )
        if cd < 0.0:
            raise ValueError(
                f"Air brake drag table row [{idx}] cd must be >= 0, got {cd!r}"
            )
        key = (float(deploy), float(mach))
        if key in seen_pairs:
            raise ValueError(
                f"Air brake drag table contains duplicate (deployment_level, mach) pair: {key!r}"
            )
        seen_pairs.add(key)
        mach_by_deploy.setdefault(float(deploy), []).append(float(mach))

    deploy_levels = sorted(mach_by_deploy)
    if len(deploy_levels) < 2:
        raise ValueError(
            "Air brake drag table requires at least 2 distinct deployment_level values, "
            f"got {len(deploy_levels)}"
        )
    if not any(math.isclose(level, 0.0, abs_tol=_GRID_BOUNDARY_TOL) for level in deploy_levels):
        raise ValueError("Air brake drag table must include deployment_level = 0.0")
    if not any(math.isclose(level, 1.0, abs_tol=_GRID_BOUNDARY_TOL) for level in deploy_levels):
        raise ValueError("Air brake drag table must include deployment_level = 1.0")

    expected_machs: list[float] | None = None
    for level in deploy_levels:
        mach_values = sorted(mach_by_deploy[level])
        if len(mach_values) < 2:
            raise ValueError(
                f"Air brake drag table deployment_level={level} requires at least 2 Mach points, "
                f"got {len(mach_values)}"
            )
        if expected_machs is None:
            expected_machs = mach_values
        elif len(mach_values) != len(expected_machs) or not all(
            math.isclose(m_cur, m_exp, abs_tol=_GRID_BOUNDARY_TOL)
            for m_cur, m_exp in zip(mach_values, expected_machs, strict=True)
        ):
            raise ValueError(
                "Air brake drag table must form a complete rectangular (deployment_level, mach) "
                f"grid: deployment_level={level} has Mach points {mach_values!r}, "
                f"expected {expected_machs!r}"
            )

    return points


class AirBrakeConstantDragSpec(BaseModel):
    """Constant air-brake drag coefficient scaled by deployment level (0 when retracted)."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    kind: Literal["constant"] = "constant"
    cd: float = Field(ge=0.0)


class AirBrakeCsvTableDragSpec(BaseModel):
    """2D (deployment_level, mach, cd) drag table loaded from a relative asset or inline points."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    kind: Literal["csv_table"] = "csv_table"
    asset_name: str | None = None
    points: tuple[tuple[float, float, float], ...] = ()

    @field_validator("asset_name")
    @classmethod
    def _validate_asset_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return require_relative_asset(value, "asset_name")

    @field_validator("points")
    @classmethod
    def _validate_points(
        cls, value: tuple[tuple[float, float, float], ...]
    ) -> tuple[tuple[float, float, float], ...]:
        if not value:
            return ()
        return validate_air_brake_drag_table(value)

    @model_validator(mode="after")
    def _require_asset_or_points(self) -> AirBrakeCsvTableDragSpec:
        if self.asset_name is None and not self.points:
            raise ValueError(
                "AirBrakeCsvTableDragSpec requires at least one of 'asset_name' or 'points'"
            )
        return self


class AirBrakeAnalyticalDragSpec(BaseModel):
    """Analytical flat-plate air-brake drag model parameterized over deployment and Mach grids."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    kind: Literal["analytical"] = "analytical"
    cd_max: float = Field(default=1.28, gt=0.0)
    compressibility_factor: float = Field(default=0.15, ge=0.0)
    deployment_grid: tuple[float, ...] = (0.0, 0.25, 0.5, 0.75, 1.0)
    mach_grid: tuple[float, ...] = (0.0, 0.3, 0.6, 0.8, 0.95, 1.05, 1.2, 1.5, 2.0)

    @field_validator("deployment_grid")
    @classmethod
    def _validate_deployment_grid(cls, value: tuple[float, ...]) -> tuple[float, ...]:
        if len(value) < 2:
            raise ValueError(
                f"deployment_grid requires at least 2 points, got {len(value)}"
            )
        prev: float | None = None
        for idx, level in enumerate(value):
            if not math.isfinite(level) or level < 0.0 or level > 1.0:
                raise ValueError(
                    f"deployment_grid[{idx}] must be finite and in [0, 1], got {level!r}"
                )
            if prev is not None and level <= prev:
                raise ValueError(
                    f"deployment_grid must strictly increase at [{idx}]: {prev} -> {level}"
                )
            prev = level
        if not math.isclose(value[0], 0.0, abs_tol=_GRID_BOUNDARY_TOL):
            raise ValueError(f"deployment_grid must start at 0.0, got {value[0]!r}")
        if not math.isclose(value[-1], 1.0, abs_tol=_GRID_BOUNDARY_TOL):
            raise ValueError(f"deployment_grid must end at 1.0, got {value[-1]!r}")
        return value

    @field_validator("mach_grid")
    @classmethod
    def _validate_mach_grid(cls, value: tuple[float, ...]) -> tuple[float, ...]:
        if len(value) < 2:
            raise ValueError(f"mach_grid requires at least 2 points, got {len(value)}")
        prev: float | None = None
        for idx, mach in enumerate(value):
            if not math.isfinite(mach) or mach < 0.0:
                raise ValueError(f"mach_grid[{idx}] must be finite and >= 0, got {mach!r}")
            if prev is not None and mach <= prev:
                raise ValueError(
                    f"mach_grid must strictly increase at [{idx}]: {prev} -> {mach}"
                )
            prev = mach
        return value


AirBrakeDragModel = Annotated[
    AirBrakeConstantDragSpec | AirBrakeCsvTableDragSpec | AirBrakeAnalyticalDragSpec,
    Field(discriminator="kind"),
]


class AirBrakeActuatorSpec(BaseModel):
    """Physical actuator slew-rate, dead-time latency, and clamping limits."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    max_rate_per_s: float = Field(default=2.0, gt=0.0)
    dead_time_s: float = Field(default=0.0, ge=0.0)
    clamp: bool = True


class AirBrakeHardwareSpec(BaseModel):
    """Air-brake mechanical and aerodynamic hardware specification attached to a rocket.

    Convention for ``reference_area_m2``:
    - When ``override_rocket_drag=False`` (default), RocketPy adds the air-brake force
      ``0.5 * rho * v^2 * reference_area_m2 * cd`` on top of the rocket's base drag;
      ``reference_area_m2`` must match the area used to normalize ``drag_model``
      (typically the full-deployed frontal blade area).
    - When ``override_rocket_drag=True``, RocketPy replaces the rocket's drag force
      entirely when ``deployment_level > 0``; ``reference_area_m2`` must be the rocket's
      reference cross-sectional area (``pi * radius_m^2``) and ``drag_model`` must
      represent the combined vehicle + air-brake drag coefficient.
    """

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    name: str = "AirBrakes"
    reference_area_m2: float = Field(gt=0.0)
    override_rocket_drag: bool = False
    drag_model: AirBrakeDragModel = Field(default_factory=AirBrakeAnalyticalDragSpec)
    actuator: AirBrakeActuatorSpec = Field(default_factory=AirBrakeActuatorSpec)
    axial_position_m: float | None = Field(default=None, ge=0.0)
    module_length_m: float = Field(default=0.12, gt=0.0)
    clearance_m: float = Field(default=0.015, ge=0.0)
    mass_kg: float = Field(default=0.0, ge=0.0)
    linked_point_mass_id: str | None = None

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        return require_non_empty_text(value, "name")

    @field_validator("linked_point_mass_id")
    @classmethod
    def _validate_linked_point_mass_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return require_non_empty_text(value, "linked_point_mass_id")


class ConstantDeploymentStrategy(BaseModel):
    """Declarative constant target deployment level in [0.0, 1.0]."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    kind: Literal["constant"] = "constant"
    deployment_level: float = Field(ge=0.0, le=1.0)


class ScheduledDeploymentStrategy(BaseModel):
    """Declarative piecewise-linear time-scheduled deployment profile."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    kind: Literal["scheduled"] = "scheduled"
    points: tuple[tuple[float, float], ...] = Field(min_length=1)

    @field_validator("points")
    @classmethod
    def _validate_points(
        cls, value: tuple[tuple[float, float], ...]
    ) -> tuple[tuple[float, float], ...]:
        prev_time: float | None = None
        for idx, (time_s, level) in enumerate(value):
            if not (math.isfinite(time_s) and math.isfinite(level)):
                raise ValueError(
                    f"ScheduledDeploymentStrategy point [{idx}] must be finite: "
                    f"{(time_s, level)!r}"
                )
            if time_s < 0.0:
                raise ValueError(
                    f"ScheduledDeploymentStrategy time_s at [{idx}] must be >= 0, got {time_s!r}"
                )
            if level < 0.0 or level > 1.0:
                raise ValueError(
                    f"ScheduledDeploymentStrategy deployment_level at [{idx}] must be in [0, 1], "
                    f"got {level!r}"
                )
            if prev_time is not None and time_s <= prev_time:
                raise ValueError(
                    f"ScheduledDeploymentStrategy time_s must strictly increase at [{idx}]: "
                    f"{prev_time} -> {time_s}"
                )
            prev_time = time_s
        return value


class TargetApogeeStrategy(BaseModel):
    """Closed-loop apogee-targeting PI/PID strategy with ballistic apogee prediction."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    kind: Literal["target_apogee"] = "target_apogee"
    target_apogee_m: float = Field(gt=0.0)
    kp: float = Field(default=0.015, gt=0.0)
    ki: float = Field(default=0.002, ge=0.0)
    kd: float = Field(default=0.0, ge=0.0)
    retract_on_descent: bool = True
    integral_limit: float = Field(default=1.0, ge=0.0)
    deadband_m: float = Field(default=2.0, ge=0.0)


AirBrakeControlStrategy = Annotated[
    ConstantDeploymentStrategy | ScheduledDeploymentStrategy | TargetApogeeStrategy,
    Field(discriminator="kind"),
]


class AirBrakeControlSpec(BaseModel):
    """Declarative air-brake control, sampling, solver overshoot, and safety interlocks."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    enabled: bool = False
    sampling_rate_hz: float = Field(default=20.0, gt=0.0)
    time_overshoot: bool = True
    deploy_after_burnout_s: float = Field(default=0.0, ge=0.0)
    max_deploy_mach: float = Field(default=0.85, gt=0.0)
    min_deploy_altitude_m: float = Field(default=0.0, ge=0.0)
    strategy: AirBrakeControlStrategy = Field(
        default_factory=lambda: ConstantDeploymentStrategy(deployment_level=0.0)
    )


@dataclass(frozen=True, slots=True)
class AirBrakeStepInput:
    """Immutable state snapshot passed to an AirBrakeControllerProtocol step."""

    time_s: float
    dt_s: float
    altitude_agl_m: float
    speed_m_s: float
    mach: float
    current_deployment: float
    vertical_speed_m_s: float = 0.0
    air_density_kg_m3: float = 1.225


@dataclass(frozen=True, slots=True)
class AirBrakeStepOutput:
    """Immutable command and actuator response returned by an AirBrakeControllerProtocol step."""

    commanded_deployment: float
    actual_deployment: float
    interlock_active: bool


@dataclass(frozen=True, slots=True)
class AirBrakeTelemetrySample:
    """Runtime telemetry sample captured per controller step for post-flight force analysis."""

    time_s: float
    commanded_deployment: float
    actual_deployment: float
    cd: float
    air_density_kg_m3: float
    speed_m_s: float
    mach: float = 0.0


@runtime_checkable
class AirBrakeControllerProtocol(Protocol):
    """Runtime behavioral contract injected by services into the RocketPy adapter."""

    def step(self, step_input: AirBrakeStepInput) -> AirBrakeStepOutput:
        """Advance controller and actuator state by one deterministic control step."""
        ...


ExclusionZoneReason = Literal[
    "nose_cone",
    "motor_casing",
    "fin_tabs",
    "internal_tube",
    "parachute",
    "point_mass",
    "rail_buttons",
    "custom",
]
ExclusionZoneSeverity = Literal["hard", "advisory"]
PlacementRankKind = Literal[
    "closest_to_burnout_cg",
    "closest_stabilizing",
    "current_position",
]


class AxialExclusionZone(BaseModel):
    """Blocked or advisory axial interval along the rocket nose_to_tail axis."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    zone_id: str
    label: str
    reason: ExclusionZoneReason
    x_start_m: float = Field(ge=0.0)
    x_end_m: float = Field(ge=0.0)
    severity: ExclusionZoneSeverity

    @field_validator("zone_id", "label")
    @classmethod
    def _validate_text(cls, value: str) -> str:
        return require_non_empty_text(value, "zone text")

    @model_validator(mode="after")
    def _validate_interval(self) -> AxialExclusionZone:
        if self.x_end_m < self.x_start_m:
            raise ValueError(
                f"x_end_m ({self.x_end_m}) must be >= x_start_m ({self.x_start_m})"
            )
        return self


class FreeAxialBay(BaseModel):
    """Contiguous unobstructed fuselage bay able to house the air-brake module."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    bay_id: str
    x_start_m: float = Field(ge=0.0)
    x_end_m: float = Field(ge=0.0)
    length_m: float = Field(gt=0.0)
    usable_center_min_m: float = Field(ge=0.0)
    usable_center_max_m: float = Field(ge=0.0)

    @field_validator("bay_id")
    @classmethod
    def _validate_bay_id(cls, value: str) -> str:
        return require_non_empty_text(value, "bay_id")

    @model_validator(mode="after")
    def _validate_bounds(self) -> FreeAxialBay:
        if self.x_end_m < self.x_start_m:
            raise ValueError(
                f"x_end_m ({self.x_end_m}) must be >= x_start_m ({self.x_start_m})"
            )
        if self.usable_center_max_m < self.usable_center_min_m:
            raise ValueError(
                f"usable_center_max_m ({self.usable_center_max_m}) must be >= "
                f"usable_center_min_m ({self.usable_center_min_m})"
            )
        return self


class AirBrakePlacementCandidate(BaseModel):
    """Evaluated axial station for the air-brake module with coupled burnout CG shift."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    rank_kind: PlacementRankKind
    bay_id: str | None = None
    axial_position_m: float = Field(ge=0.0)
    burnout_cg_before_m: float
    burnout_cg_after_m: float
    offset_from_burnout_cg_m: float
    offset_from_burnout_cg_cal: float
    distance_to_fin_leading_edge_m: float | None = None
    burnout_static_margin_cal: float | None = None
    loaded_static_margin_cal: float | None = None
    is_valid: bool
    warnings: tuple[str, ...] = ()


class AirBrakePlacementReport(BaseModel):
    """Complete air-brake packaging, exclusion-zone, and burnout-CG placement analysis."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    burnout_cg_m: float
    loaded_cg_m: float | None = None
    cp_axial_m: float | None = None
    fuselage_start_m: float = Field(ge=0.0)
    fuselage_end_m: float = Field(ge=0.0)
    module_length_m: float = Field(gt=0.0)
    clearance_m: float = Field(ge=0.0)
    effective_module_mass_kg: float = Field(ge=0.0)
    exclusion_zones: tuple[AxialExclusionZone, ...] = ()
    free_bays: tuple[FreeAxialBay, ...] = ()
    recommended_closest: AirBrakePlacementCandidate | None = None
    recommended_stabilizing: AirBrakePlacementCandidate | None = None
    current_evaluation: AirBrakePlacementCandidate | None = None


__all__ = [
    "AirBrakeActuatorSpec",
    "AirBrakeAnalyticalDragSpec",
    "AirBrakeConstantDragSpec",
    "AirBrakeControlSpec",
    "AirBrakeControlStrategy",
    "AirBrakeControllerProtocol",
    "AirBrakeCsvTableDragSpec",
    "AirBrakeDragModel",
    "AirBrakeHardwareSpec",
    "AirBrakePlacementCandidate",
    "AirBrakePlacementReport",
    "AirBrakeStepInput",
    "AirBrakeStepOutput",
    "AirBrakeTelemetrySample",
    "AxialExclusionZone",
    "ConstantDeploymentStrategy",
    "ExclusionZoneReason",
    "ExclusionZoneSeverity",
    "FreeAxialBay",
    "PlacementRankKind",
    "ScheduledDeploymentStrategy",
    "TargetApogeeStrategy",
    "validate_air_brake_drag_table",
]
