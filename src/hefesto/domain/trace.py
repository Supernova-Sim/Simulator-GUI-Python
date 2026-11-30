"""Typed calculation trace contracts, watchpoints, flight snapshots, and opt-in collector."""

from __future__ import annotations

import math
import time
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from hefesto.domain._validators import require_non_empty_text

TraceStatus = Literal["ok", "warn", "fail", "skipped"]
TraceStageId = Literal[
    "inputs",
    "motor_geometry",
    "structure_inertia",
    "aerodynamics",
    "flight_6dof",
    "safety_flutter",
]
WatchpointSeverity = Literal["warn", "fail"]
TraceMode = Literal["preview", "simulation"]

_DEFAULT_STAGE_TITLES: dict[TraceStageId, str] = {
    "inputs": "Entradas da Missão",
    "motor_geometry": "Geometria do Motor",
    "structure_inertia": "Estrutura & Inércia",
    "aerodynamics": "Aerodinâmica (Cd)",
    "flight_6dof": "Voo 6-DOF",
    "safety_flutter": "Segurança & Flutter",
}


def _validate_finite_or_str(value: float | str | None, name: str) -> float | str | None:
    if isinstance(value, bool):
        raise ValueError(f"{name} must not be bool, got {value!r}")
    if isinstance(value, (int, float)):
        numeric = float(value)
        if not math.isfinite(numeric):
            raise ValueError(f"{name} must be finite, got {value!r}")
        return numeric
    return value


class TraceStep(BaseModel):
    """Single instrumented calculation step with symbolic equation and real substituted values."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    step_id: str
    label: str
    symbol: str
    formula: str
    substituted: str
    value: float | str | None
    unit: str
    status: TraceStatus
    source_ref: str
    component_id: str | None = None
    notes: str = ""

    @field_validator("step_id", "label", "symbol", "formula", "substituted", "source_ref")
    @classmethod
    def _validate_required_texts(cls, value: str) -> str:
        return require_non_empty_text(value, "trace step text")

    @field_validator("value")
    @classmethod
    def _validate_value(cls, value: float | str | None) -> float | str | None:
        return _validate_finite_or_str(value, "value")


class TraceStage(BaseModel):
    """One pipeline stage in the Run & Debug call stack."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    stage_id: TraceStageId
    title: str
    status: TraceStatus
    duration_ms: float = Field(ge=0.0)
    steps: tuple[TraceStep, ...] = ()

    @field_validator("title")
    @classmethod
    def _validate_title(cls, value: str) -> str:
        return require_non_empty_text(value, "title")


class WatchpointAlert(BaseModel):
    """Automatic threshold violation detected during trace capture."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    watchpoint_id: str
    label: str
    condition: str
    observed_value: float | str
    threshold_value: float | str
    unit: str
    severity: WatchpointSeverity
    stage_id: str
    time_s: float | None = None

    @field_validator("watchpoint_id", "label", "condition", "stage_id")
    @classmethod
    def _validate_texts(cls, value: str) -> str:
        return require_non_empty_text(value, "watchpoint text")

    @field_validator("observed_value", "threshold_value")
    @classmethod
    def _validate_values(cls, value: float | str) -> float | str:
        validated = _validate_finite_or_str(value, "watchpoint value")
        assert validated is not None
        return validated


class CalculationTrace(BaseModel):
    """Complete Run & Debug calculation trace across all pipeline stages."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    mode: TraceMode
    stages: tuple[TraceStage, ...] = ()
    watchpoints: tuple[WatchpointAlert, ...] = ()
    total_duration_ms: float = Field(ge=0.0)


class FlightInstantSnapshot(BaseModel):
    """Interpolated flight state at a single instant t for the Time Scrubber."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    time_s: float
    altitude_agl_m: float
    vertical_speed_m_s: float
    speed_m_s: float
    mach: float | None = None
    acceleration_m_s2: float | None = None
    air_brake_commanded: float | None = None
    air_brake_actual: float | None = None
    air_brake_cd: float | None = None


class _StageBuffer:
    """Mutable internal accumulator for one stage inside TraceCollector."""

    def __init__(self, stage_id: TraceStageId, title: str, started_s: float) -> None:
        self.stage_id = stage_id
        self.title = title
        self.started_s = started_s
        self.duration_ms: float | None = None
        self.explicit_status: TraceStatus | None = None
        self.steps: list[TraceStep] = []


class TraceCollector:
    """Lightweight opt-in calculation trace collector (pure Python, zero I/O)."""

    def __init__(self, mode: TraceMode = "simulation") -> None:
        self._mode: TraceMode = mode
        self._stages: dict[TraceStageId, _StageBuffer] = {}
        self._stage_order: list[TraceStageId] = []
        self._active_stage_id: TraceStageId | None = None
        self._watchpoints: list[WatchpointAlert] = []

    def begin_stage(self, stage_id: TraceStageId, title: str | None = None) -> None:
        """Open or resume a pipeline stage and start its monotonic timer."""
        resolved_title = title if title is not None else _DEFAULT_STAGE_TITLES[stage_id]
        if stage_id not in self._stages:
            self._stages[stage_id] = _StageBuffer(stage_id, resolved_title, time.perf_counter())
            self._stage_order.append(stage_id)
        else:
            self._stages[stage_id].started_s = time.perf_counter()
            if title is not None:
                self._stages[stage_id].title = resolved_title
        self._active_stage_id = stage_id

    def record_step(
        self,
        *,
        step_id: str,
        label: str,
        symbol: str,
        formula: str,
        substituted: str,
        value: float | str | None,
        unit: str,
        status: TraceStatus = "ok",
        source_ref: str,
        component_id: str | None = None,
        notes: str = "",
        stage_id: TraceStageId | None = None,
    ) -> None:
        """Append a TraceStep to the explicit or currently active stage."""
        target_stage = stage_id if stage_id is not None else self._active_stage_id
        if target_stage is None:
            target_stage = "structure_inertia"
        if target_stage not in self._stages:
            self.begin_stage(target_stage)
        step = TraceStep(
            step_id=step_id,
            label=label,
            symbol=symbol,
            formula=formula,
            substituted=substituted,
            value=value,
            unit=unit,
            status=status,
            source_ref=source_ref,
            component_id=component_id,
            notes=notes,
        )
        self._stages[target_stage].steps.append(step)

    def end_stage(
        self,
        stage_id: TraceStageId | None = None,
        *,
        status: TraceStatus | None = None,
        duration_ms: float | None = None,
    ) -> None:
        """Finalize a stage's elapsed duration and optional explicit status."""
        target = stage_id if stage_id is not None else self._active_stage_id
        if target is None or target not in self._stages:
            return
        buf = self._stages[target]
        elapsed = (
            max(0.0, float(duration_ms))
            if duration_ms is not None
            else max(0.0, (time.perf_counter() - buf.started_s) * 1000.0)
        )
        buf.duration_ms = elapsed
        if status is not None:
            buf.explicit_status = status
        if self._active_stage_id == target:
            self._active_stage_id = None

    def add_watchpoint(
        self,
        *,
        watchpoint_id: str,
        label: str,
        condition: str,
        observed_value: float | str,
        threshold_value: float | str,
        unit: str,
        severity: WatchpointSeverity,
        stage_id: str,
        time_s: float | None = None,
    ) -> None:
        """Record an automatic WatchpointAlert."""
        self._watchpoints.append(
            WatchpointAlert(
                watchpoint_id=watchpoint_id,
                label=label,
                condition=condition,
                observed_value=observed_value,
                threshold_value=threshold_value,
                unit=unit,
                severity=severity,
                stage_id=stage_id,
                time_s=time_s,
            )
        )

    @staticmethod
    def _derive_stage_status(buf: _StageBuffer) -> TraceStatus:
        if buf.explicit_status is not None:
            return buf.explicit_status
        statuses = {step.status for step in buf.steps}
        if "fail" in statuses:
            return "fail"
        if "warn" in statuses:
            return "warn"
        if buf.steps and statuses == {"skipped"}:
            return "skipped"
        return "ok"

    def build(self) -> CalculationTrace:
        """Freeze collected stages and watchpoints into an immutable CalculationTrace."""
        stages: list[TraceStage] = []
        now = time.perf_counter()
        for stage_id in self._stage_order:
            buf = self._stages[stage_id]
            duration_ms = (
                buf.duration_ms
                if buf.duration_ms is not None
                else max(0.0, (now - buf.started_s) * 1000.0)
            )
            stages.append(
                TraceStage(
                    stage_id=buf.stage_id,
                    title=buf.title,
                    status=self._derive_stage_status(buf),
                    duration_ms=duration_ms,
                    steps=tuple(buf.steps),
                )
            )
        total_ms = sum(stage.duration_ms for stage in stages)
        return CalculationTrace(
            mode=self._mode,
            stages=tuple(stages),
            watchpoints=tuple(self._watchpoints),
            total_duration_ms=total_ms,
        )


__all__ = [
    "CalculationTrace",
    "FlightInstantSnapshot",
    "TraceCollector",
    "TraceMode",
    "TraceStage",
    "TraceStageId",
    "TraceStatus",
    "TraceStep",
    "WatchpointAlert",
    "WatchpointSeverity",
]
