"""Parametric 2D rocket blueprint geometry domain contracts (nose_to_tail, SI meters)."""

from __future__ import annotations

import math
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from hefesto.domain._validators import require_non_empty_text

BlueprintComponentKind = Literal[
    "nose_cone",
    "body_tube",
    "transition",
    "fin_set",
    "motor_casing",
    "propellant_grain",
    "parachute",
    "point_mass",
    "rail_buttons",
    "air_brake",
]
BlueprintLayer = Literal["external", "internal", "control"]
BlueprintMarkerKind = Literal["cg_dry", "cg_loaded", "cp"]


class BlueprintPolygon(BaseModel):
    """Closed 2D polygon in nose_to_tail coordinates (x axial, y radial from centerline)."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    component_id: str
    component_kind: BlueprintComponentKind
    label: str
    layer: BlueprintLayer
    points_m: tuple[tuple[float, float], ...] = Field(min_length=3)
    metadata_summary: str

    @field_validator("component_id", "label")
    @classmethod
    def _validate_text(cls, value: str) -> str:
        return require_non_empty_text(value, "blueprint text")

    @field_validator("points_m")
    @classmethod
    def _validate_points(
        cls, points: tuple[tuple[float, float], ...]
    ) -> tuple[tuple[float, float], ...]:
        for idx, (x_m, y_m) in enumerate(points):
            if not (math.isfinite(x_m) and math.isfinite(y_m)):
                raise ValueError(
                    f"BlueprintPolygon point [{idx}] must be finite: {(x_m, y_m)!r}"
                )
        return points


class BlueprintMarker(BaseModel):
    """Axial reference marker (dry CG, loaded CG, or CP) along nose_to_tail centerline."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    kind: BlueprintMarkerKind
    label: str
    x_axial_m: float

    @field_validator("label")
    @classmethod
    def _validate_label(cls, value: str) -> str:
        return require_non_empty_text(value, "label")


class RocketBlueprintGeometry(BaseModel):
    """Complete parametric 2D rocket blueprint payload for vector rendering."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    total_length_m: float = Field(gt=0.0)
    max_radius_m: float = Field(gt=0.0)
    shapes: tuple[BlueprintPolygon, ...] = ()
    markers: tuple[BlueprintMarker, ...] = ()
    scale_bars_m: tuple[float, ...] = ()

    @field_validator("scale_bars_m")
    @classmethod
    def _validate_scale_bars(cls, values: tuple[float, ...]) -> tuple[float, ...]:
        for idx, tick in enumerate(values):
            if not math.isfinite(tick) or tick < 0.0:
                raise ValueError(
                    f"scale_bars_m[{idx}] must be finite and >= 0, got {tick!r}"
                )
        return values


__all__ = [
    "BlueprintComponentKind",
    "BlueprintLayer",
    "BlueprintMarker",
    "BlueprintMarkerKind",
    "BlueprintPolygon",
    "RocketBlueprintGeometry",
]
