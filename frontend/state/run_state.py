"""Simulation execution state, signatures, results, errors, and race-condition guards."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from pydantic import ValidationError

from frontend.components.metrics_cards import (
    DEFAULT_BALLISTICS_METRIC_KEYS,
    DEFAULT_FLIGHT_METRIC_KEYS,
)
from frontend.state.catalog_state import CatalogState
from frontend.state.editor_state import RocketEditorState
from frontend.state.topics import StateTopic
from hefesto.domain import (
    BallisticsResult,
    ExecutionAuditReport,
    FlightSafetyReport,
    GeometryValidationError,
    SafetyReport,
    SimulationConfig,
    SimulationResult,
)
from hefesto.services import (
    DEFAULT_MOTOR_ID,
    ServiceAlert,
    SimulationServiceError,
    build_execution_audit_report,
    compose_simulation_config,
    evaluate_simulation_flight_safety,
    run_ballistics_check,
    run_deterministic,
)

DEFAULT_PINNED_WATCH_IDS: tuple[str, ...] = (
    "structure.dry_mass",
    "structure.cg_dry",
    "flight.apogee_agl",
    "safety.flight.static_margin",
)


def classify_run_error(exc: Exception) -> tuple[str, str, tuple[ServiceAlert, ...]]:
    """Map domain, service, I/O, and unexpected exceptions to (stage, message, alerts)."""
    if isinstance(exc, GeometryValidationError):
        return ("geometry", str(exc), ())

    if isinstance(exc, SimulationServiceError):
        return (exc.stage, exc.message, exc.alerts)

    if isinstance(exc, FileNotFoundError):
        text = str(exc)
        lowered = text.lower()
        if "atmosphere" in lowered or ".nc" in lowered:
            return (
                "flight",
                f"Arquivo atmosférico NetCDF (.nc) ausente — simulação bloqueada "
                f"(sem fallback ISA): {text}",
                (),
            )
        return ("validation", f"Asset obrigatório ausente: {text}", ())

    if isinstance(exc, (ValidationError, ValueError)):
        return ("validation", str(exc), ())

    return ("simulation", f"{type(exc).__name__}: {exc}", ())


@dataclass
class SimulationRunState:
    """In-memory execution lifecycle, telemetry results, errors, and stale-result guards."""

    repo_root: str | None = None
    is_running: bool = False
    simulation_config: SimulationConfig | None = None
    last_result: SimulationResult | None = None
    last_flight_safety: FlightSafetyReport | None = None
    last_audit: ExecutionAuditReport | None = None
    ballistics_preview: BallisticsResult | None = None
    safety_preview: SafetyReport | None = None
    last_error: str | None = None
    last_error_stage: str | None = None
    last_alerts: tuple[ServiceAlert, ...] = ()
    status_message: str = "Pronto para configurar e simular."
    selected_flight_metrics: tuple[str, ...] = DEFAULT_FLIGHT_METRIC_KEYS
    selected_ballistics_metrics: tuple[str, ...] = DEFAULT_BALLISTICS_METRIC_KEYS
    auto_save_runs: bool = False
    debug_drawer_open: bool = False
    capture_trace_enabled: bool = True
    selected_trace_stage_id: str | None = None
    selected_trace_step_id: str | None = None
    pinned_watch_ids: tuple[str, ...] = DEFAULT_PINNED_WATCH_IDS
    scrubber_time_s: float = 0.0
    _run_token: int = field(default=0, repr=False, compare=False)
    _topic_notifier: Callable[[StateTopic], None] | None = field(
        default=None, repr=False, compare=False
    )

    def bind_topic_notifier(self, notifier: Callable[[StateTopic], None] | None) -> None:
        """Bind a topic-scoped notification callback (e.g. AppState.notify)."""
        self._topic_notifier = notifier

    def _emit_simulation(self) -> None:
        if self._topic_notifier is not None:
            self._topic_notifier(StateTopic.SIMULATION)

    def set_debug_drawer_open(self, is_open: bool) -> bool:
        """Open or close the Run & Debug drawer and emit StateTopic.SIMULATION."""
        self.debug_drawer_open = is_open
        self._emit_simulation()
        return self.debug_drawer_open

    def toggle_debug_drawer(self) -> bool:
        """Toggle the Run & Debug drawer visibility and emit StateTopic.SIMULATION."""
        return self.set_debug_drawer_open(not self.debug_drawer_open)

    def set_capture_trace_enabled(self, enabled: bool) -> bool:
        """Toggle opt-in CalculationTrace capture for subsequent 6-DOF runs."""
        self.capture_trace_enabled = enabled
        self._emit_simulation()
        return self.capture_trace_enabled

    def select_trace_stage(self, stage_id: str | None) -> str | None:
        """Select a stage in the Run & Debug call stack and emit StateTopic.SIMULATION."""
        cleaned = stage_id.strip() if isinstance(stage_id, str) and stage_id.strip() else None
        self.selected_trace_stage_id = cleaned
        self._emit_simulation()
        return self.selected_trace_stage_id

    def select_trace_step(
        self,
        step_id: str | None,
        *,
        stage_id: str | None = None,
    ) -> str | None:
        """Select a step (and optional stage) in the Run & Debug inspector."""
        if stage_id is not None:
            self.selected_trace_stage_id = stage_id.strip() or None
        cleaned = step_id.strip() if isinstance(step_id, str) and step_id.strip() else None
        self.selected_trace_step_id = cleaned
        self._emit_simulation()
        return self.selected_trace_step_id

    def toggle_watch_pin(self, step_id: str) -> tuple[str, ...]:
        """Pin or unpin a step_id in the Run & Debug Watch list and emit SIMULATION."""
        cleaned = step_id.strip()
        if not cleaned:
            return self.pinned_watch_ids
        if cleaned in self.pinned_watch_ids:
            self.pinned_watch_ids = tuple(item for item in self.pinned_watch_ids if item != cleaned)
        else:
            self.pinned_watch_ids = (*self.pinned_watch_ids, cleaned)
        self._emit_simulation()
        return self.pinned_watch_ids

    def set_scrubber_time(self, time_s: float) -> float:
        """Update the Time Scrubber instant in seconds and emit StateTopic.SIMULATION."""
        self.scrubber_time_s = max(0.0, float(time_s))
        self._emit_simulation()
        return self.scrubber_time_s

    def invalidate(self, *, clear_ballistics: bool = False) -> None:
        """Drop telemetry produced by a previous rocket/motor/drag configuration."""
        self.last_result = None
        self.last_flight_safety = None
        self.last_audit = None
        self.simulation_config = None
        self.safety_preview = None
        if clear_ballistics:
            self.ballistics_preview = None

    def clear_error(self) -> None:
        """Clear previous blocking error and structured service alerts."""
        self.last_error = None
        self.last_error_stage = None
        self.last_alerts = ()

    def set_error(
        self,
        message: str,
        *,
        stage: str = "simulation",
        alerts: tuple[ServiceAlert, ...] = (),
    ) -> None:
        """Record an error message and optional ServiceAlerts without crashing the UI."""
        self.last_error = message
        self.last_error_stage = stage
        self.last_alerts = tuple(alerts)
        self.status_message = f"Erro ({stage}): {message}"

    def simulation_signature(
        self,
        catalog_state: CatalogState,
        editor_state: RocketEditorState,
    ) -> tuple[object, ...]:
        """Return an immutable snapshot of every input that defines the next 6-DOF run."""
        return (
            catalog_state.selected_mission_id,
            catalog_state.selected_rocket_id,
            catalog_state.selected_motor_id,
            catalog_state.selected_site_id,
            catalog_state.selected_limits_id,
            editor_state.launch_config,
            editor_state.mass_mode,
            editor_state.fin_geometry_mode,
            editor_state.drag_factor,
            editor_state.thrust_factor,
            editor_state.dry_mass_override_kg,
            editor_state.motor_overrides,
            editor_state.output_selection,
            editor_state.working_rocket_spec,
            editor_state.air_brakes_control,
        )

    def motor_check_signature(
        self,
        motor_id: str,
        catalog_state: CatalogState,
        editor_state: RocketEditorState,
    ) -> tuple[object, ...]:
        """Return an immutable snapshot of inputs that define a motor ballistics check."""
        return (
            motor_id,
            editor_state.motor_overrides,
            catalog_state.selected_limits_id,
            editor_state.working_rocket_spec,
        )

    def begin_run(self, *, status_message: str) -> int:
        """Mark execution active, clear errors, and issue a monotonic race-guard token."""
        self._run_token += 1
        self.is_running = True
        self.clear_error()
        self.status_message = status_message
        return self._run_token

    def finish_run(self) -> None:
        """Mark execution inactive."""
        self.is_running = False

    def apply_result(
        self,
        result: SimulationResult,
        *,
        config: SimulationConfig | None = None,
    ) -> None:
        """Apply a completed or loaded SimulationResult into active telemetry state."""
        resolved_config = (
            result.executed_config
            if result.executed_config is not None
            else (config if config is not None else self.simulation_config)
        )
        self.last_result = result
        self.scrubber_time_s = 0.0
        self.simulation_config = resolved_config
        self.ballistics_preview = result.ballistics
        self.safety_preview = result.safety
        self.last_flight_safety = evaluate_simulation_flight_safety(result)
        self.last_audit = build_execution_audit_report(
            result,
            resolved_config,
            repo_root=self.repo_root,
        )
        self.clear_error()
        self.status_message = (
            f"Simulação concluída: apogeu {result.flight.apogee_agl_m:.1f} m AGL"
        )

    def commit_simulation_result(
        self,
        result: SimulationResult,
        *,
        config: SimulationConfig,
        expected_signature: tuple[object, ...],
        current_signature: tuple[object, ...],
        token: int | None = None,
    ) -> bool:
        """Apply result only if inputs and run token still match; discard stale results."""
        if current_signature != expected_signature or (
            token is not None and token != self._run_token
        ):
            self.status_message = (
                "Configuração alterada durante a simulação; resultado antigo descartado."
            )
            return False
        self.simulation_config = config
        self.apply_result(result, config=config)
        return True

    def commit_motor_check_result(
        self,
        ballistics: BallisticsResult,
        safety: SafetyReport,
        *,
        expected_signature: tuple[object, ...],
        current_signature: tuple[object, ...],
        token: int | None = None,
    ) -> bool:
        """Apply motor check result only if inputs and run token still match."""
        if current_signature != expected_signature or (
            token is not None and token != self._run_token
        ):
            self.status_message = (
                "Configuração alterada durante o motor check; resultado antigo descartado."
            )
            return False
        self.ballistics_preview = ballistics
        self.safety_preview = safety
        self.status_message = (
            f"Balística concluída para '{ballistics.motor_name}': "
            f"empuxo máx. {ballistics.max_thrust_n:.1f} N"
        )
        return True

    def compose_config(
        self,
        catalog_state: CatalogState,
        editor_state: RocketEditorState,
    ) -> SimulationConfig:
        """Compose and validate a picklable SimulationConfig from catalog and editor state."""
        # Compose in calculated mode first so UI dry_mass_override_kg can be applied
        # before SimulationConfig enforces mass_mode='measured' invariants.
        base_config = compose_simulation_config(
            mission_id=catalog_state.selected_mission_id,
            rocket_id=catalog_state.selected_rocket_id,
            motor_id=catalog_state.selected_motor_id,
            site_id=catalog_state.selected_site_id,
            limits_id=catalog_state.selected_limits_id,
            launch=editor_state.launch_config,
            mass_mode="calculated",
            fin_geometry_mode=editor_state.fin_geometry_mode,
            drag_factor=editor_state.drag_factor,
            thrust_factor=editor_state.thrust_factor,
            motor_overrides=editor_state.motor_overrides,
            output_selection=editor_state.output_selection,
            rocket_spec=editor_state.working_rocket_spec,
            rocket_preset_id=catalog_state.selected_rocket_id,
            air_brakes_control=editor_state.air_brakes_control,
            repo_root=self.repo_root,
        )
        mission = base_config.mission
        if editor_state.mass_mode == "measured":
            if editor_state.dry_mass_override_kg is None:
                raise ValueError(
                    "mass_mode='measured' exige o campo 'Massa Seca Medida (kg)' preenchido."
                )
            updated_rocket = mission.rocket.model_copy(
                update={"dry_mass_override_kg": editor_state.dry_mass_override_kg}
            )
            mission = mission.model_copy(update={"rocket": updated_rocket})

        resolved_config = SimulationConfig(
            mission=mission,
            mass_mode=editor_state.mass_mode,
            fin_geometry_mode=editor_state.fin_geometry_mode,
            drag_factor=editor_state.drag_factor,
            thrust_factor=editor_state.thrust_factor,
            motor_overrides=editor_state.motor_overrides,
            output_selection=editor_state.output_selection,
        )
        self.simulation_config = resolved_config
        self.clear_error()
        return resolved_config

    def _current_result_matches_active_motor(
        self,
        catalog_state: CatalogState,
        editor_state: RocketEditorState,
    ) -> bool:
        result = self.last_result
        if result is None or result.executed_config is None:
            return False
        active_rocket = editor_state.ensure_working_rocket(
            catalog_state.selected_rocket_id,
            catalog_state.selected_motor_id,
        )
        return result.executed_config.mission.rocket.motor == active_rocket.motor

    def run_simulation_sync(
        self,
        catalog_state: CatalogState,
        editor_state: RocketEditorState,
        *,
        config: SimulationConfig | None = None,
        reuse_active_config: bool = False,
    ) -> SimulationResult | None:
        """Execute deterministic 6-DOF simulation synchronously via hefesto.services."""
        try:
            if config is not None:
                target_config = config
            elif reuse_active_config and self.simulation_config is not None:
                target_config = self.simulation_config
            else:
                target_config = self.compose_config(catalog_state, editor_state)

            result = run_deterministic(
                target_config,
                repo_root=self.repo_root,
                capture_trace=self.capture_trace_enabled,
            )
            self.simulation_config = target_config
            self.apply_result(result, config=target_config)
            return result
        except Exception as exc:
            stage, message, alerts = classify_run_error(exc)
            self.set_error(message, stage=stage, alerts=alerts)
            return None

    def run_motor_check_sync(
        self,
        catalog_state: CatalogState,
        editor_state: RocketEditorState,
    ) -> tuple[BallisticsResult, SafetyReport] | None:
        """Execute ballistics and 5-criteria check synchronously on the active rocket's motor."""
        if self.last_result is not None and not self._current_result_matches_active_motor(
            catalog_state, editor_state
        ):
            self.invalidate(clear_ballistics=True)
            editor_state.last_casing_resize_result = None

        rocket = editor_state.ensure_working_rocket(
            catalog_state.selected_rocket_id,
            catalog_state.selected_motor_id,
        )
        motor_id = rocket.motor.name or catalog_state.selected_motor_id or DEFAULT_MOTOR_ID
        try:
            ballistics, safety = run_ballistics_check(
                motor_id=motor_id,
                overrides=editor_state.motor_overrides,
                limits_id=catalog_state.selected_limits_id,
                casing=rocket.motor.casing,
                repo_root=self.repo_root,
            )
            self.ballistics_preview = ballistics
            self.safety_preview = safety
            self.status_message = (
                f"Balística concluída para '{ballistics.motor_name}': "
                f"empuxo máx. {ballistics.max_thrust_n:.1f} N"
            )
            return ballistics, safety
        except Exception as exc:
            stage, message, alerts = classify_run_error(exc)
            self.set_error(message, stage=stage, alerts=alerts)
            return None


__all__ = ["DEFAULT_PINNED_WATCH_IDS", "SimulationRunState", "classify_run_error"]
