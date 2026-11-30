"""Reactive NiceGUI application state facade composing cohesive topic-based sub-states."""

from __future__ import annotations

from collections.abc import Callable, Collection
from pathlib import Path

from nicegui import context

from frontend.components.metrics_cards import (
    DEFAULT_BALLISTICS_METRIC_KEYS,
    DEFAULT_FLIGHT_METRIC_KEYS,
)
from frontend.state.catalog_state import CatalogState
from frontend.state.editor_state import RocketEditorState, default_gui_launch_config
from frontend.state.history_state import MAX_COMPARISON_RUNS, HistoryState
from frontend.state.run_state import SimulationRunState
from frontend.state.topics import StateTopic, TopicBus
from hefesto.domain import (
    BallisticsResult,
    CasingResizeResult,
    CasingScalingMode,
    CatalogOverview,
    DragCurveTable,
    DragSource,
    ExecutionAuditReport,
    FinGeometryMode,
    FlightSafetyReport,
    GeometryValidationError,
    LaunchConfig,
    MassMode,
    MissionPreset,
    MotorOverride,
    MotorOverrideOption,
    MotorPreset,
    OutputSelection,
    RocketSpec,
    RunSummary,
    SafetyReport,
    SimulationConfig,
    SimulationResult,
    SurfaceFinish,
)
from hefesto.services import (
    DEFAULT_LIMITS_ID,
    DEFAULT_MOTOR_ID,
    DEFAULT_ROCKET_ID,
    DEFAULT_SITE_ID,
    DEFAULT_TARGET_CASE_SAFETY_FACTOR,
    ServiceAlert,
    SimulationServiceError,
    load_mission_preset,
)

_CLIENT_STATE_KEY = "hefesto_app_state"


class AppState:
    """Facade composing CatalogState, RocketEditorState, SimulationRunState, and HistoryState."""

    def __init__(
        self,
        *,
        repo_root: str | None = None,
        selected_mission_id: str | None = None,
        selected_rocket_id: str = DEFAULT_ROCKET_ID,
        selected_motor_id: str | None = DEFAULT_MOTOR_ID,
        selected_site_id: str = DEFAULT_SITE_ID,
        selected_limits_id: str = DEFAULT_LIMITS_ID,
        launch_config: LaunchConfig | None = None,
        mass_mode: MassMode = "calculated",
        fin_geometry_mode: FinGeometryMode = "freeform",
        drag_factor: float = 1.0,
        thrust_factor: float = 1.0,
        dry_mass_override_kg: float | None = None,
        motor_overrides: tuple[MotorOverride, ...] = (),
        output_selection: OutputSelection | None = None,
        working_rocket_spec: RocketSpec | None = None,
        has_unsaved_rocket_changes: bool = False,
        casing_scaling_mode: CasingScalingMode = "tubular_delta",
        casing_material_preset: str = "aluminum_6061_t6",
        casing_density_kg_m3: float = 2700.0,
        casing_target_safety_factor: float = DEFAULT_TARGET_CASE_SAFETY_FACTOR,
        selected_flight_metrics: tuple[str, ...] = DEFAULT_FLIGHT_METRIC_KEYS,
        selected_ballistics_metrics: tuple[str, ...] = DEFAULT_BALLISTICS_METRIC_KEYS,
        auto_save_runs: bool = False,
    ) -> None:
        self.repo_root = repo_root
        self.catalog_state = CatalogState(
            repo_root=repo_root,
            selected_mission_id=selected_mission_id,
            selected_rocket_id=selected_rocket_id,
            selected_motor_id=selected_motor_id,
            selected_site_id=selected_site_id,
            selected_limits_id=selected_limits_id,
        )
        self.editor_state = RocketEditorState(
            repo_root=repo_root,
            working_rocket_spec=working_rocket_spec,
            is_dirty=has_unsaved_rocket_changes,
            launch_config=(
                launch_config if launch_config is not None else default_gui_launch_config()
            ),
            mass_mode=mass_mode,
            fin_geometry_mode=fin_geometry_mode,
            drag_factor=drag_factor,
            thrust_factor=thrust_factor,
            dry_mass_override_kg=dry_mass_override_kg,
            motor_overrides=motor_overrides,
            output_selection=(
                output_selection if output_selection is not None else OutputSelection.all()
            ),
            casing_scaling_mode=casing_scaling_mode,
            casing_material_preset=casing_material_preset,
            casing_density_kg_m3=casing_density_kg_m3,
            casing_target_safety_factor=casing_target_safety_factor,
        )
        self.run_state = SimulationRunState(
            repo_root=repo_root,
            selected_flight_metrics=selected_flight_metrics,
            selected_ballistics_metrics=selected_ballistics_metrics,
            auto_save_runs=auto_save_runs,
        )
        self.history_state = HistoryState(repo_root=repo_root)
        self._bus = TopicBus()

    # ------------------------------------------------------------------
    # Topic-scoped observer API
    # ------------------------------------------------------------------

    def subscribe(
        self,
        callback: Callable[[], None],
        topics: Collection[StateTopic] | None = None,
        *,
        is_alive: Callable[[], bool] | None = None,
    ) -> Callable[[], None]:
        """Register a UI refresh callback for the given topics (defaults to ALL)."""
        return self._bus.subscribe(callback, topics=topics, is_alive=is_alive)

    def notify(self, *topics: StateTopic) -> None:
        """Notify listeners subscribed to the emitted topics (defaults to ALL)."""
        self._bus.notify(*topics)

    @property
    def listener_count(self) -> int:
        """Number of currently active listeners across all topics."""
        return self._bus.listener_count()

    # ------------------------------------------------------------------
    # Property delegates: CatalogState
    # ------------------------------------------------------------------

    @property
    def catalog(self) -> CatalogOverview | None:
        return self.catalog_state.catalog

    @catalog.setter
    def catalog(self, value: CatalogOverview | None) -> None:
        self.catalog_state.catalog = value

    @property
    def selected_mission_id(self) -> str | None:
        return self.catalog_state.selected_mission_id

    @selected_mission_id.setter
    def selected_mission_id(self, value: str | None) -> None:
        self.catalog_state.selected_mission_id = value

    @property
    def selected_rocket_id(self) -> str:
        return self.catalog_state.selected_rocket_id

    @selected_rocket_id.setter
    def selected_rocket_id(self, value: str) -> None:
        self.catalog_state.selected_rocket_id = value

    @property
    def selected_motor_id(self) -> str | None:
        return self.catalog_state.selected_motor_id

    @selected_motor_id.setter
    def selected_motor_id(self, value: str | None) -> None:
        self.catalog_state.selected_motor_id = value

    @property
    def selected_site_id(self) -> str:
        return self.catalog_state.selected_site_id

    @selected_site_id.setter
    def selected_site_id(self, value: str) -> None:
        self.catalog_state.selected_site_id = value

    @property
    def selected_limits_id(self) -> str:
        return self.catalog_state.selected_limits_id

    @selected_limits_id.setter
    def selected_limits_id(self, value: str) -> None:
        self.catalog_state.selected_limits_id = value

    # ------------------------------------------------------------------
    # Property delegates: RocketEditorState
    # ------------------------------------------------------------------

    @property
    def launch_config(self) -> LaunchConfig:
        return self.editor_state.launch_config

    @launch_config.setter
    def launch_config(self, value: LaunchConfig) -> None:
        self.editor_state.launch_config = value

    @property
    def mass_mode(self) -> MassMode:
        return self.editor_state.mass_mode

    @mass_mode.setter
    def mass_mode(self, value: MassMode) -> None:
        self.editor_state.mass_mode = value

    @property
    def fin_geometry_mode(self) -> FinGeometryMode:
        return self.editor_state.fin_geometry_mode

    @fin_geometry_mode.setter
    def fin_geometry_mode(self, value: FinGeometryMode) -> None:
        self.editor_state.fin_geometry_mode = value

    @property
    def drag_factor(self) -> float:
        return self.editor_state.drag_factor

    @drag_factor.setter
    def drag_factor(self, value: float) -> None:
        self.editor_state.drag_factor = value

    @property
    def thrust_factor(self) -> float:
        return self.editor_state.thrust_factor

    @thrust_factor.setter
    def thrust_factor(self, value: float) -> None:
        self.editor_state.thrust_factor = value

    @property
    def dry_mass_override_kg(self) -> float | None:
        return self.editor_state.dry_mass_override_kg

    @dry_mass_override_kg.setter
    def dry_mass_override_kg(self, value: float | None) -> None:
        self.editor_state.dry_mass_override_kg = value

    @property
    def motor_overrides(self) -> tuple[MotorOverride, ...]:
        return self.editor_state.motor_overrides

    @motor_overrides.setter
    def motor_overrides(self, value: tuple[MotorOverride, ...]) -> None:
        self.editor_state.motor_overrides = value

    @property
    def output_selection(self) -> OutputSelection:
        return self.editor_state.output_selection

    @output_selection.setter
    def output_selection(self, value: OutputSelection) -> None:
        self.editor_state.output_selection = value

    @property
    def working_rocket_spec(self) -> RocketSpec | None:
        return self.editor_state.working_rocket_spec

    @working_rocket_spec.setter
    def working_rocket_spec(self, value: RocketSpec | None) -> None:
        self.editor_state.working_rocket_spec = value

    @property
    def has_unsaved_rocket_changes(self) -> bool:
        return self.editor_state.is_dirty

    @has_unsaved_rocket_changes.setter
    def has_unsaved_rocket_changes(self, value: bool) -> None:
        self.editor_state.is_dirty = value

    @property
    def casing_scaling_mode(self) -> CasingScalingMode:
        return self.editor_state.casing_scaling_mode

    @casing_scaling_mode.setter
    def casing_scaling_mode(self, value: CasingScalingMode) -> None:
        self.editor_state.casing_scaling_mode = value

    @property
    def casing_material_preset(self) -> str:
        return self.editor_state.casing_material_preset

    @casing_material_preset.setter
    def casing_material_preset(self, value: str) -> None:
        self.editor_state.casing_material_preset = value

    @property
    def casing_density_kg_m3(self) -> float:
        return self.editor_state.casing_density_kg_m3

    @casing_density_kg_m3.setter
    def casing_density_kg_m3(self, value: float) -> None:
        self.editor_state.casing_density_kg_m3 = value

    @property
    def casing_target_safety_factor(self) -> float:
        return self.editor_state.casing_target_safety_factor

    @casing_target_safety_factor.setter
    def casing_target_safety_factor(self, value: float) -> None:
        self.editor_state.casing_target_safety_factor = value

    @property
    def last_casing_resize_result(self) -> CasingResizeResult | None:
        return self.editor_state.last_casing_resize_result

    @last_casing_resize_result.setter
    def last_casing_resize_result(self, value: CasingResizeResult | None) -> None:
        self.editor_state.last_casing_resize_result = value

    @property
    def rasaero_csv_content(self) -> str | None:
        return self.editor_state.rasaero_csv_content

    @rasaero_csv_content.setter
    def rasaero_csv_content(self, value: str | None) -> None:
        self.editor_state.rasaero_csv_content = value

    @property
    def rasaero_csv_filename(self) -> str:
        return self.editor_state.rasaero_csv_filename

    @rasaero_csv_filename.setter
    def rasaero_csv_filename(self, value: str) -> None:
        self.editor_state.rasaero_csv_filename = value

    @property
    def rasaero_alpha_deg(self) -> float:
        return self.editor_state.rasaero_alpha_deg

    @rasaero_alpha_deg.setter
    def rasaero_alpha_deg(self, value: float) -> None:
        self.editor_state.rasaero_alpha_deg = value

    @property
    def rasaero_alpha_options(self) -> tuple[float, ...]:
        return self.editor_state.rasaero_alpha_options

    @rasaero_alpha_options.setter
    def rasaero_alpha_options(self, value: tuple[float, ...]) -> None:
        self.editor_state.rasaero_alpha_options = value

    @property
    def rasaero_mach_range(self) -> tuple[float, float] | None:
        return self.editor_state.rasaero_mach_range

    @rasaero_mach_range.setter
    def rasaero_mach_range(self, value: tuple[float, float] | None) -> None:
        self.editor_state.rasaero_mach_range = value

    @property
    def drag_chart_max_mach(self) -> float:
        return self.editor_state.drag_chart_max_mach

    @drag_chart_max_mach.setter
    def drag_chart_max_mach(self, value: float) -> None:
        self.editor_state.drag_chart_max_mach = value

    # ------------------------------------------------------------------
    # Property delegates: SimulationRunState
    # ------------------------------------------------------------------

    @property
    def selected_flight_metrics(self) -> tuple[str, ...]:
        return self.run_state.selected_flight_metrics

    @selected_flight_metrics.setter
    def selected_flight_metrics(self, value: tuple[str, ...]) -> None:
        self.run_state.selected_flight_metrics = value

    @property
    def selected_ballistics_metrics(self) -> tuple[str, ...]:
        return self.run_state.selected_ballistics_metrics

    @selected_ballistics_metrics.setter
    def selected_ballistics_metrics(self, value: tuple[str, ...]) -> None:
        self.run_state.selected_ballistics_metrics = value

    @property
    def auto_save_runs(self) -> bool:
        return self.run_state.auto_save_runs

    @auto_save_runs.setter
    def auto_save_runs(self, value: bool) -> None:
        self.run_state.auto_save_runs = value

    @property
    def simulation_config(self) -> SimulationConfig | None:
        return self.run_state.simulation_config

    @simulation_config.setter
    def simulation_config(self, value: SimulationConfig | None) -> None:
        self.run_state.simulation_config = value

    @property
    def current_result(self) -> SimulationResult | None:
        return self.run_state.last_result

    @current_result.setter
    def current_result(self, value: SimulationResult | None) -> None:
        self.run_state.last_result = value

    @property
    def current_audit_report(self) -> ExecutionAuditReport | None:
        return self.run_state.last_audit

    @current_audit_report.setter
    def current_audit_report(self, value: ExecutionAuditReport | None) -> None:
        self.run_state.last_audit = value

    @property
    def last_flight_safety(self) -> FlightSafetyReport | None:
        return self.run_state.last_flight_safety

    @last_flight_safety.setter
    def last_flight_safety(self, value: FlightSafetyReport | None) -> None:
        self.run_state.last_flight_safety = value

    @property
    def ballistics_preview(self) -> BallisticsResult | None:
        return self.run_state.ballistics_preview

    @ballistics_preview.setter
    def ballistics_preview(self, value: BallisticsResult | None) -> None:
        self.run_state.ballistics_preview = value

    @property
    def safety_preview(self) -> SafetyReport | None:
        return self.run_state.safety_preview

    @safety_preview.setter
    def safety_preview(self, value: SafetyReport | None) -> None:
        self.run_state.safety_preview = value

    @property
    def is_running(self) -> bool:
        return self.run_state.is_running

    @is_running.setter
    def is_running(self, value: bool) -> None:
        self.run_state.is_running = value

    @property
    def last_error(self) -> str | None:
        return self.run_state.last_error

    @last_error.setter
    def last_error(self, value: str | None) -> None:
        self.run_state.last_error = value

    @property
    def last_error_stage(self) -> str | None:
        return self.run_state.last_error_stage

    @last_error_stage.setter
    def last_error_stage(self, value: str | None) -> None:
        self.run_state.last_error_stage = value

    @property
    def last_alerts(self) -> tuple[ServiceAlert, ...]:
        return self.run_state.last_alerts

    @last_alerts.setter
    def last_alerts(self, value: tuple[ServiceAlert, ...]) -> None:
        self.run_state.last_alerts = value

    @property
    def status_message(self) -> str:
        return self.run_state.status_message

    @status_message.setter
    def status_message(self, value: str) -> None:
        self.run_state.status_message = value

    # ------------------------------------------------------------------
    # Property delegates: HistoryState
    # ------------------------------------------------------------------

    @property
    def run_summaries(self) -> tuple[RunSummary, ...]:
        return self.history_state.run_summaries

    @run_summaries.setter
    def run_summaries(self, value: tuple[RunSummary, ...]) -> None:
        self.history_state.run_summaries = value

    # ------------------------------------------------------------------
    # Coordinated facade methods
    # ------------------------------------------------------------------

    def invalidate_simulation_results(self, *, clear_ballistics: bool = False) -> None:
        """Drop results produced by a previous rocket/motor/drag configuration."""
        self.run_state.invalidate(clear_ballistics=clear_ballistics)
        if clear_ballistics:
            self.editor_state.last_casing_resize_result = None

    def clear_error(self) -> None:
        """Clear previous blocking error and structured service alerts."""
        self.run_state.clear_error()

    def simulation_signature(self) -> tuple[object, ...]:
        """Return an immutable snapshot of every input that defines the next 6-DOF run."""
        return self.run_state.simulation_signature(self.catalog_state, self.editor_state)

    def set_error(
        self,
        message: str,
        *,
        stage: str = "simulation",
        alerts: tuple[ServiceAlert, ...] = (),
        topic: StateTopic = StateTopic.SIMULATION,
    ) -> None:
        """Record an error message and optional ServiceAlerts without crashing the UI."""
        self.run_state.set_error(message, stage=stage, alerts=alerts)
        self.notify(topic)

    def refresh_catalog(self) -> CatalogOverview:
        """Load CatalogOverview and keep default selections aligned with available presets."""
        overview = self.catalog_state.refresh()
        self.notify(StateTopic.CATALOG)
        return overview

    def refresh_runs(self) -> tuple[RunSummary, ...]:
        """Refresh saved run snapshot summaries without creating data/runs/."""
        summaries = self.history_state.refresh()
        self.notify(StateTopic.HISTORY)
        return summaries

    def initialize(self, *, compose_default: bool = True) -> AppState:
        """Populate catalog metadata, run history, and initial SimulationConfig."""
        try:
            self.refresh_catalog()
            self.refresh_runs()
            if compose_default and self.run_state.simulation_config is None:
                self.compose_config()
                self.run_state.status_message = "Catálogo carregado. Pronto para simular."
                self.notify(StateTopic.SIMULATION)
        except (GeometryValidationError, SimulationServiceError, ValueError) as exc:
            self.set_error(str(exc), stage="initialization")
        return self

    def ensure_working_rocket(self) -> RocketSpec:
        """Return the active in-memory RocketSpec, loading the selected preset if needed."""
        return self.editor_state.ensure_working_rocket(
            self.catalog_state.selected_rocket_id,
            self.catalog_state.selected_motor_id,
        )

    def update_working_rocket(
        self,
        rocket: RocketSpec,
        *,
        mark_unsaved: bool = True,
    ) -> RocketSpec:
        """Store an edited RocketSpec for session use without mutating disk presets."""
        updated = self.editor_state.update_working_rocket(rocket, mark_unsaved=mark_unsaved)
        self.invalidate_simulation_results(clear_ballistics=True)
        self.clear_error()
        self.notify(StateTopic.EDITOR, StateTopic.SIMULATION)
        return updated

    def reset_working_rocket(self) -> RocketSpec:
        """Discard session edits and reload the selected rocket preset from catalog."""
        reloaded = self.editor_state.reset_working_rocket(
            self.catalog_state.selected_rocket_id,
            self.catalog_state.selected_motor_id,
        )
        self.invalidate_simulation_results(clear_ballistics=True)
        self.run_state.status_message = (
            f"Foguete restaurado para o preset '{self.catalog_state.selected_rocket_id}'."
        )
        self.clear_error()
        self.notify(StateTopic.EDITOR, StateTopic.SIMULATION)
        return reloaded

    def save_working_rocket_preset(
        self,
        preset_id: str,
        *,
        preset_name: str | None = None,
        overwrite: bool = False,
    ) -> Path:
        """Persist working_rocket_spec as a catalog preset, never replacing hefesto_v1."""
        saved_path = self.editor_state.save_working_rocket_preset(
            preset_id,
            catalog_state=self.catalog_state,
            preset_name=preset_name,
            overwrite=overwrite,
        )
        self.invalidate_simulation_results(clear_ballistics=True)
        self.run_state.status_message = f"Preset de foguete salvo: {preset_id.strip()}"
        self.notify(StateTopic.CATALOG, StateTopic.EDITOR, StateTopic.SIMULATION)
        return saved_path

    def available_motor_ids(self) -> tuple[str, ...]:
        """List selectable motor IDs: catalog presets first, then auto-discovered .ric."""
        return self.catalog_state.available_motor_ids()

    def selectable_motor_options(self) -> dict[str, str]:
        """Build motor dropdown options, flagging motors that came from a raw .ric asset."""
        return self.catalog_state.selectable_motor_options()

    def available_motor_override_options(self) -> tuple[MotorOverrideOption, ...]:
        """List guided OpenMotor override options for the currently selected motor preset."""
        return self.catalog_state.available_motor_override_options(
            self.editor_state.working_rocket_spec
        )

    def compose_config(self) -> SimulationConfig:
        """Compose and validate a picklable SimulationConfig from current UI selections."""
        return self.run_state.compose_config(self.catalog_state, self.editor_state)

    def set_simulation_config(self, config: SimulationConfig) -> None:
        """Store an externally edited SimulationConfig and sync scalar UI mirror fields."""
        self.invalidate_simulation_results()
        self.run_state.simulation_config = config
        self.editor_state.sync_from_simulation_config(config)
        self.clear_error()
        self.notify(StateTopic.EDITOR, StateTopic.SIMULATION)

    def apply_simulation_result(self, result: SimulationResult) -> None:
        """Apply a completed or loaded SimulationResult into active telemetry state."""
        self.run_state.apply_result(result)
        self.notify(StateTopic.SIMULATION)

    def load_motor_into_session(self, motor_id: str) -> None:
        """Select a catalog motor, rebind it into the active rocket, and reset overrides."""
        cleaned_id = self.editor_state.bind_motor(
            motor_id,
            catalog_state=self.catalog_state,
        )
        self.invalidate_simulation_results(clear_ballistics=True)
        self.run_state.status_message = (
            f"Motor selecionado para simulação: '{cleaned_id}'."
            if cleaned_id
            else "Motor atual do foguete mantido."
        )
        self.clear_error()
        self.notify(StateTopic.CATALOG, StateTopic.EDITOR, StateTopic.SIMULATION)

    def import_motor_ric(
        self,
        filename: str,
        raw_bytes: bytes,
        *,
        save_to_catalog: bool = True,
        overwrite: bool = False,
    ) -> MotorPreset:
        """Import an uploaded .ric motor and bind it to the active rocket."""
        preset = self.editor_state.import_motor_ric(
            filename,
            raw_bytes,
            catalog_state=self.catalog_state,
            save_to_catalog=save_to_catalog,
            overwrite=overwrite,
        )
        self.invalidate_simulation_results(clear_ballistics=True)
        self.clear_error()
        self.run_state.status_message = (
            f"Motor '{preset.name}' importado de '{filename}' e aplicado ao foguete ativo."
        )
        self.notify(StateTopic.CATALOG, StateTopic.EDITOR, StateTopic.SIMULATION)
        return preset

    def load_rocket_into_config(self, rocket_id: str) -> RocketSpec:
        """Select a catalog rocket preset and load it as the active working_rocket_spec."""
        self.catalog_state.selected_rocket_id = rocket_id
        self.editor_state.last_casing_resize_result = None
        reloaded = self.editor_state.reset_working_rocket(
            self.catalog_state.selected_rocket_id,
            self.catalog_state.selected_motor_id,
        )
        self.invalidate_simulation_results(clear_ballistics=True)
        self.run_state.status_message = (
            f"Foguete restaurado para o preset '{self.catalog_state.selected_rocket_id}'."
        )
        self.clear_error()
        self.notify(StateTopic.CATALOG, StateTopic.EDITOR, StateTopic.SIMULATION)
        return reloaded

    def apply_mission_preset(
        self,
        mission_id: str,
        *,
        load_mission_rocket: bool = False,
    ) -> MissionPreset:
        """Apply a mission's site/atmosphere/launch while optionally replacing the rocket."""
        preset = load_mission_preset(mission_id, repo_root=self.repo_root)
        self.catalog_state.selected_mission_id = mission_id
        self.catalog_state.selected_site_id = preset.environment_preset_name
        self.editor_state.launch_config = preset.launch
        if load_mission_rocket:
            self.catalog_state.selected_rocket_id = preset.rocket_preset_name
            self.catalog_state.selected_motor_id = None
            self.editor_state.reset_working_rocket(
                self.catalog_state.selected_rocket_id,
                self.catalog_state.selected_motor_id,
            )
            self.invalidate_simulation_results(clear_ballistics=True)
        else:
            self.invalidate_simulation_results(clear_ballistics=True)
        self.run_state.status_message = (
            f"Missão aplicada: {mission_id} — {self.atmosphere_summary()}"
        )
        self.clear_error()
        self.notify(StateTopic.CATALOG, StateTopic.EDITOR, StateTopic.SIMULATION)
        return preset

    def clear_mission_selection(self) -> None:
        """Drop the mission preset so manual site/launch selections take effect."""
        if self.catalog_state.selected_mission_id is None:
            return
        self.catalog_state.selected_mission_id = None
        self.invalidate_simulation_results(clear_ballistics=True)
        self.run_state.status_message = f"Missão removida — {self.atmosphere_summary()}"
        self.notify(StateTopic.CATALOG, StateTopic.SIMULATION)

    def atmosphere_summary(self) -> str:
        """Describe which atmosphere/site the next simulation will execute."""
        return self.catalog_state.atmosphere_summary()

    def apply_motor_casing_update(
        self,
        *,
        new_length_m: float | None = None,
        mode: CasingScalingMode | None = None,
        material_density_kg_m3: float | None = None,
        motor_position_m: float | None = None,
        grain_separation_m: float | None = None,
        internal_clearance_m: float | None = None,
        wall_thickness_m: float | None = None,
        fixed_hardware_mass_kg: float | None = None,
    ) -> CasingResizeResult:
        """Resize motor casing and update mass/CG/inertia on working_rocket_spec."""
        resize_result, changed = self.editor_state.apply_motor_casing_update(
            selected_rocket_id=self.catalog_state.selected_rocket_id,
            selected_motor_id=self.catalog_state.selected_motor_id,
            new_length_m=new_length_m,
            mode=mode,
            material_density_kg_m3=material_density_kg_m3,
            motor_position_m=motor_position_m,
            grain_separation_m=grain_separation_m,
            internal_clearance_m=internal_clearance_m,
            wall_thickness_m=wall_thickness_m,
            fixed_hardware_mass_kg=fixed_hardware_mass_kg,
        )
        if not changed:
            self.clear_error()
            self.notify(StateTopic.EDITOR)
            return resize_result
        self.run_state.invalidate(clear_ballistics=True)
        self.clear_error()
        self.notify(StateTopic.EDITOR, StateTopic.SIMULATION)
        return resize_result

    def fixed_hardware_mass_kg(self) -> float:
        """Return the closures/nozzle mass implied by the active motor dry mass."""
        return self.editor_state.fixed_hardware_mass_kg(
            self.catalog_state.selected_rocket_id,
            self.catalog_state.selected_motor_id,
        )

    def auto_size_motor_casing_wall(
        self,
        target_safety_factor: float | None = None,
    ) -> RocketSpec:
        """Auto-size the casing wall to the thinnest wall meeting target FS at peak P0."""
        updated = self.editor_state.auto_size_motor_casing_wall(
            target_safety_factor,
            selected_rocket_id=self.catalog_state.selected_rocket_id,
            selected_motor_id=self.catalog_state.selected_motor_id,
        )
        self.invalidate_simulation_results(clear_ballistics=True)
        self.clear_error()
        self.notify(StateTopic.EDITOR, StateTopic.SIMULATION)
        return updated

    def restore_motor_casing_from_preset(self) -> RocketSpec:
        """Restore motor casing, grain separation, and motor position from catalog presets."""
        updated = self.editor_state.restore_motor_casing_from_preset(
            catalog_state=self.catalog_state,
        )
        self.invalidate_simulation_results(clear_ballistics=True)
        self.clear_error()
        self.notify(StateTopic.EDITOR, StateTopic.SIMULATION)
        return updated

    def preset_ork_drag_table(self) -> DragCurveTable | None:
        """Return the Cd table extracted from the preset's OpenRocket <flightdata>, if any."""
        return self.catalog_state.preset_ork_drag_table()

    def import_rasaero_csv(
        self,
        csv_content: str,
        filename: str = "rasaero.csv",
        *,
        alpha_deg: float = 0.0,
    ) -> RocketSpec:
        """Install a RASAero II CSV as the session Cd source and remember it for alpha swaps."""
        updated = self.editor_state.import_rasaero_csv(
            csv_content,
            filename,
            alpha_deg=alpha_deg,
            selected_rocket_id=self.catalog_state.selected_rocket_id,
            selected_motor_id=self.catalog_state.selected_motor_id,
        )
        self.invalidate_simulation_results(clear_ballistics=True)
        self.run_state.status_message = f"Curvas RASAero II importadas de '{filename}'."
        self.clear_error()
        self.notify(StateTopic.EDITOR, StateTopic.SIMULATION)
        return updated

    def set_rasaero_alpha(self, alpha_deg: float) -> RocketSpec:
        """Re-import the session RASAero II CSV at another angle of attack."""
        updated = self.editor_state.set_rasaero_alpha(
            alpha_deg,
            selected_rocket_id=self.catalog_state.selected_rocket_id,
            selected_motor_id=self.catalog_state.selected_motor_id,
        )
        self.invalidate_simulation_results(clear_ballistics=True)
        self.run_state.status_message = (
            f"Curvas RASAero II importadas de '{self.editor_state.rasaero_csv_filename}'."
        )
        self.clear_error()
        self.notify(StateTopic.EDITOR, StateTopic.SIMULATION)
        return updated

    def set_working_drag_source(self, drag_source: DragSource) -> RocketSpec:
        """Switch the active Cd source, materializing whichever curves that source needs."""
        updated = self.editor_state.set_working_drag_source(
            drag_source,
            catalog_state=self.catalog_state,
        )
        self.invalidate_simulation_results(clear_ballistics=True)
        self.clear_error()
        self.notify(StateTopic.EDITOR, StateTopic.SIMULATION)
        return updated

    def set_working_surface_finish(self, finish: SurfaceFinish) -> RocketSpec:
        """Change the surface roughness and refresh analytical drag immediately."""
        updated = self.editor_state.set_working_surface_finish(
            finish,
            selected_rocket_id=self.catalog_state.selected_rocket_id,
            selected_motor_id=self.catalog_state.selected_motor_id,
        )
        self.invalidate_simulation_results(clear_ballistics=True)
        self.clear_error()
        self.notify(StateTopic.EDITOR, StateTopic.SIMULATION)
        return updated

    def run_simulation(
        self,
        config: SimulationConfig | None = None,
        *,
        reuse_active_config: bool = False,
    ) -> SimulationResult | None:
        """Execute 6-DOF deterministic simulation via services and capture domain/service errors."""
        self.run_state.begin_run(status_message="Executando simulação 6-DOF...")
        self.notify(StateTopic.SIMULATION)
        try:
            result = self.run_state.run_simulation_sync(
                self.catalog_state,
                self.editor_state,
                config=config,
                reuse_active_config=reuse_active_config,
            )
            if result is not None and self.run_state.auto_save_runs:
                self.save_current_run()
            return result
        finally:
            self.run_state.finish_run()
            self.notify(StateTopic.SIMULATION)

    def run_motor_check(self) -> tuple[BallisticsResult, SafetyReport] | None:
        """Execute ballistics and the 5-criteria check on the active rocket's motor casing."""
        self.run_state.begin_run(status_message="Executando balística interna do motor...")
        self.notify(StateTopic.SIMULATION)
        try:
            return self.run_state.run_motor_check_sync(self.catalog_state, self.editor_state)
        finally:
            self.run_state.finish_run()
            self.notify(StateTopic.SIMULATION)

    def save_current_run(self) -> RunSummary | None:
        """Persist current_result to data/runs/ on explicit user demand."""
        if self.run_state.last_result is None:
            self.set_error(
                "Nenhuma simulação executada para salvar.",
                stage="storage",
                topic=StateTopic.HISTORY,
            )
            return None
        try:
            summary = self.history_state.save_run(self.run_state.last_result)
            self.clear_error()
            self.run_state.status_message = f"Snapshot salvo: {summary.run_id}"
            self.notify(StateTopic.HISTORY)
            return summary
        except (OSError, ValueError) as exc:
            self.set_error(str(exc), stage="storage", topic=StateTopic.HISTORY)
            return None

    def load_saved_run(self, run_id: str) -> SimulationResult | None:
        """Load a previously saved run snapshot into current_result."""
        try:
            result = self.history_state.load_run(run_id)
            self.run_state.apply_result(result)
            self.run_state.status_message = f"Snapshot carregado: {result.run_id}"
            self.notify(StateTopic.HISTORY, StateTopic.SIMULATION)
            return result
        except (FileNotFoundError, ValueError) as exc:
            self.set_error(str(exc), stage="storage", topic=StateTopic.HISTORY)
            return None

    def delete_saved_run(self, run_id: str) -> bool:
        """Delete a saved run snapshot and refresh the history list."""
        try:
            self.history_state.delete_run(run_id)
            self.clear_error()
            self.run_state.status_message = f"Snapshot removido: {run_id}"
            self.notify(StateTopic.HISTORY)
            return True
        except (FileNotFoundError, ValueError) as exc:
            self.set_error(str(exc), stage="storage", topic=StateTopic.HISTORY)
            return False


def create_app_state(
    *,
    repo_root: str | None = None,
    initialize: bool = False,
) -> AppState:
    """Create a fresh AppState instance, optionally initializing catalog and defaults."""
    state = AppState(repo_root=repo_root)
    if initialize:
        state.initialize()
    return state


def get_client_state(repo_root: str | None = None) -> AppState:
    """Return per-client AppState when inside a NiceGUI client context, else a fresh AppState."""
    try:
        client_storage = context.client.storage
    except RuntimeError:
        return create_app_state(repo_root=repo_root, initialize=True)

    existing = client_storage.get(_CLIENT_STATE_KEY)
    if isinstance(existing, AppState):
        return existing

    state = create_app_state(repo_root=repo_root, initialize=True)
    client_storage[_CLIENT_STATE_KEY] = state
    return state


__all__ = [
    "MAX_COMPARISON_RUNS",
    "AppState",
    "CatalogState",
    "HistoryState",
    "RocketEditorState",
    "SimulationRunState",
    "StateTopic",
    "TopicBus",
    "create_app_state",
    "get_client_state",
]
