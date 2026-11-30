"""Session rocket editor state: working spec, dirty flag, drag, casing, .ork, and overrides."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from frontend.state.catalog_state import CatalogState
from frontend.state.topics import StateTopic
from hefesto.domain import (
    AirBrakeActuatorSpec,
    AirBrakeAnalyticalDragSpec,
    AirBrakeControlSpec,
    AirBrakeCsvTableDragSpec,
    AirBrakeHardwareSpec,
    AirBrakePlacementCandidate,
    CasingResizeResult,
    CasingScalingMode,
    DragSource,
    FinGeometryMode,
    LaunchConfig,
    MassMode,
    MotorOverride,
    MotorPreset,
    MotorSpec,
    OrkImportSummary,
    OutputSelection,
    PointMassComponent,
    RocketComponent,
    RocketSpec,
    SimulationConfig,
    SurfaceFinish,
)
from hefesto.services import (
    DEFAULT_MIN_CASE_SAFETY_FACTOR,
    DEFAULT_ROCKET_ID,
    DEFAULT_TARGET_CASE_SAFETY_FACTOR,
    analyze_working_air_brake_placement,
    auto_size_rocket_motor_casing,
    estimate_motor_casing_fixed_hardware_mass_kg,
    import_and_save_ork_rocket,
    import_openmotor_ric,
    import_rasaero_drag_csv,
    list_rasaero_csv_angles,
    load_drag_curve_asset,
    load_motor_spec,
    load_rocket_preset,
    load_rocket_spec,
    parse_air_brake_drag_csv,
    preview_ork_import,
    recalculate_rocket_structure,
    rocket_preset_from_spec,
    save_rocket_preset,
    update_rocket_motor_casing_length,
    with_analytical_drag,
)

BlueprintViewMode = Literal["cutaway", "external", "ghost_diff"]


def default_gui_launch_config() -> LaunchConfig:
    """Default launch ramp settings displayed when the GUI opens."""
    return LaunchConfig(
        inclination_deg=84.0,
        heading_deg=270.0,
        rail_length_m=6.48,
    )


@dataclass
class RocketEditorState:
    """Editable in-memory rocket, launch, aerodynamics, casing, and motor override state."""

    repo_root: str | None = None
    working_rocket_spec: RocketSpec | None = None
    is_dirty: bool = False
    launch_config: LaunchConfig = field(default_factory=default_gui_launch_config)
    mass_mode: MassMode = "calculated"
    fin_geometry_mode: FinGeometryMode = "freeform"
    drag_factor: float = 1.0
    thrust_factor: float = 1.0
    dry_mass_override_kg: float | None = None
    motor_overrides: tuple[MotorOverride, ...] = ()
    output_selection: OutputSelection = field(default_factory=OutputSelection.all)
    casing_scaling_mode: CasingScalingMode = "tubular_delta"
    casing_material_preset: str = "aluminum_6061_t6"
    casing_density_kg_m3: float = 2700.0
    casing_target_safety_factor: float = DEFAULT_TARGET_CASE_SAFETY_FACTOR
    last_casing_resize_result: CasingResizeResult | None = None
    rasaero_csv_content: str | None = None
    rasaero_csv_filename: str = "rasaero.csv"
    rasaero_alpha_deg: float = 0.0
    rasaero_alpha_options: tuple[float, ...] = ()
    rasaero_mach_range: tuple[float, float] | None = None
    drag_chart_max_mach: float = 1.5
    ork_preview_summary: OrkImportSummary | None = None
    air_brakes_control: AirBrakeControlSpec | None = None
    air_brakes_csv_filename: str | None = None
    air_brakes_csv_points: tuple[tuple[float, float, float], ...] = ()
    selected_component_id: str | None = None
    blueprint_view_mode: BlueprintViewMode = "cutaway"
    baseline_blueprint_snapshot: RocketSpec | None = None
    show_air_brake_placement_overlay: bool = False
    _topic_notifier: Callable[[StateTopic], None] | None = field(
        default=None, repr=False, compare=False
    )

    def bind_topic_notifier(self, notifier: Callable[[StateTopic], None] | None) -> None:
        """Bind a topic-scoped notification callback (e.g. AppState.notify)."""
        self._topic_notifier = notifier

    def _emit_topics(self, *topics: StateTopic) -> None:
        if self._topic_notifier is None:
            return
        for topic in topics:
            self._topic_notifier(topic)

    def select_blueprint_component(self, component_id: str | None) -> str | None:
        """Select or clear the highlighted component in the 2D blueprint and emit EDITOR."""
        cleaned = (
            component_id.strip()
            if isinstance(component_id, str) and component_id.strip()
            else None
        )
        self.selected_component_id = cleaned
        if self._topic_notifier is not None:
            self._topic_notifier(StateTopic.EDITOR)
        return self.selected_component_id

    def set_blueprint_view_mode(self, mode: BlueprintViewMode) -> BlueprintViewMode:
        """Switch blueprint view mode ('cutaway', 'external', 'ghost_diff') and emit EDITOR."""
        if mode not in ("cutaway", "external", "ghost_diff"):
            raise ValueError(f"Modo de visualização inválido para o blueprint: {mode!r}")
        self.blueprint_view_mode = mode
        if self._topic_notifier is not None:
            self._topic_notifier(StateTopic.EDITOR)
        return self.blueprint_view_mode

    def ensure_working_rocket(
        self,
        selected_rocket_id: str,
        selected_motor_id: str | None,
    ) -> RocketSpec:
        """Return active in-memory RocketSpec, loading the selected preset if needed."""
        if self.working_rocket_spec is None:
            self.working_rocket_spec = load_rocket_spec(
                selected_rocket_id,
                motor_id=selected_motor_id,
                repo_root=self.repo_root,
            )
            self.is_dirty = False
            if self.baseline_blueprint_snapshot is None:
                self.baseline_blueprint_snapshot = self.working_rocket_spec
        return self.working_rocket_spec

    def update_working_rocket(
        self,
        rocket: RocketSpec,
        *,
        mark_unsaved: bool = True,
    ) -> RocketSpec:
        """Store an edited RocketSpec in session memory without mutating disk presets."""
        self.working_rocket_spec = rocket
        self.is_dirty = mark_unsaved
        self.dry_mass_override_kg = rocket.dry_mass_override_kg
        return rocket

    def reset_working_rocket(
        self,
        selected_rocket_id: str,
        selected_motor_id: str | None,
    ) -> RocketSpec:
        """Discard session edits and reload the selected rocket preset from catalog."""
        reloaded = load_rocket_spec(
            selected_rocket_id,
            motor_id=selected_motor_id,
            repo_root=self.repo_root,
        )
        self.working_rocket_spec = reloaded
        self.is_dirty = False
        self.dry_mass_override_kg = reloaded.dry_mass_override_kg
        self.rasaero_csv_content = None
        self.rasaero_alpha_options = ()
        self.rasaero_mach_range = None
        self.air_brakes_csv_filename = None
        self.air_brakes_csv_points = ()
        self.baseline_blueprint_snapshot = reloaded
        self.selected_component_id = None
        self.show_air_brake_placement_overlay = False
        return reloaded

    def save_working_rocket_preset(
        self,
        preset_id: str,
        *,
        catalog_state: CatalogState,
        preset_name: str | None = None,
        overwrite: bool = False,
    ) -> Path:
        """Persist working_rocket_spec as a catalog preset, never replacing hefesto_v1."""
        cleaned_id = preset_id.strip()
        if not cleaned_id:
            raise ValueError("Informe um ID válido para o novo preset de foguete.")
        if cleaned_id == DEFAULT_ROCKET_ID:
            raise ValueError(
                f"Não é permitido sobrescrever o preset Golden Master '{DEFAULT_ROCKET_ID}'."
            )
        if (
            not overwrite
            and catalog_state.catalog is not None
            and cleaned_id in catalog_state.catalog.rocket_presets
        ):
            raise FileExistsError(
                f"Já existe um preset de foguete com o ID '{cleaned_id}'. "
                "Marque 'Sobrescrever preset existente' para confirmar a substituição."
            )
        rocket = self.ensure_working_rocket(
            catalog_state.selected_rocket_id,
            catalog_state.selected_motor_id,
        )
        if rocket.drag_source == "rasaero_csv":
            raise ValueError(
                "Curvas CSV do RASAero II vivem apenas na sessão (o preset guarda um asset de "
                "arrasto). Volte para 'CSV Legado' ou 'Analítico Geométrico' antes de salvar."
            )
        resolved_name = (
            preset_name.strip() if preset_name and preset_name.strip() else cleaned_id
        )
        updated_rocket = rocket.model_copy(update={"name": resolved_name})
        base_preset = (
            load_rocket_preset(catalog_state.selected_rocket_id, repo_root=self.repo_root)
            if catalog_state.catalog
            and catalog_state.selected_rocket_id in catalog_state.catalog.rocket_presets
            else None
        )
        preset = rocket_preset_from_spec(
            updated_rocket,
            motor_preset_name=catalog_state.selected_motor_id
            or (base_preset.motor_preset_name if base_preset else None),
            power_off_drag_asset=base_preset.power_off_drag_asset if base_preset else None,
            power_on_drag_asset=base_preset.power_on_drag_asset if base_preset else None,
        )
        saved_path = save_rocket_preset(
            preset,
            preset_id=cleaned_id,
            overwrite=overwrite,
            repo_root=self.repo_root,
        )
        self.working_rocket_spec = updated_rocket
        self.is_dirty = False
        catalog_state.selected_rocket_id = cleaned_id
        catalog_state.refresh()
        return saved_path

    def bind_motor(
        self,
        motor_id: str,
        *,
        catalog_state: CatalogState,
    ) -> str:
        """Select a catalog motor, rebind it into working_rocket_spec, and reset overrides."""
        cleaned_id = motor_id.strip()
        rocket = self.ensure_working_rocket(
            catalog_state.selected_rocket_id,
            catalog_state.selected_motor_id,
        )
        rebound_motor: MotorSpec | None = None
        if cleaned_id:
            rebound_motor = load_motor_spec(cleaned_id, repo_root=self.repo_root)
        if rebound_motor is not None:
            self.working_rocket_spec = recalculate_rocket_structure(
                rocket.model_copy(update={"motor": rebound_motor})
            )
            self.is_dirty = True
        catalog_state.selected_motor_id = cleaned_id or None
        self.motor_overrides = ()
        return cleaned_id

    def import_motor_ric(
        self,
        filename: str,
        raw_bytes: bytes,
        *,
        catalog_state: CatalogState,
        save_to_catalog: bool = True,
        overwrite: bool = False,
    ) -> MotorPreset:
        """Import an uploaded .ric motor and bind it to the active working rocket."""
        preset = import_openmotor_ric(
            filename,
            raw_bytes,
            save_to_catalog=save_to_catalog,
            overwrite=overwrite,
            repo_root=self.repo_root,
        )
        catalog_state.refresh()
        catalog_state.selected_motor_id = preset.name
        self.motor_overrides = ()
        motor_spec = load_motor_spec(preset.name, simulate_ric=True, repo_root=self.repo_root)
        rocket = self.ensure_working_rocket(
            catalog_state.selected_rocket_id,
            catalog_state.selected_motor_id,
        )
        self.working_rocket_spec = recalculate_rocket_structure(
            rocket.model_copy(update={"motor": motor_spec})
        )
        self.is_dirty = True
        return preset

    def apply_motor_casing_update(
        self,
        *,
        selected_rocket_id: str,
        selected_motor_id: str | None,
        new_length_m: float | None = None,
        mode: CasingScalingMode | None = None,
        material_density_kg_m3: float | None = None,
        motor_position_m: float | None = None,
        grain_separation_m: float | None = None,
        internal_clearance_m: float | None = None,
        wall_thickness_m: float | None = None,
        fixed_hardware_mass_kg: float | None = None,
    ) -> tuple[CasingResizeResult, bool]:
        """Resize motor casing and return (resize_result, rocket_changed)."""
        rocket = self.ensure_working_rocket(selected_rocket_id, selected_motor_id)
        if self.baseline_blueprint_snapshot is None:
            self.baseline_blueprint_snapshot = rocket
        resolved_mode = self.casing_scaling_mode if mode is None else mode
        resolved_density = (
            self.casing_density_kg_m3
            if material_density_kg_m3 is None
            else float(material_density_kg_m3)
        )
        resolved_length = (
            rocket.motor.casing.length_m if new_length_m is None else float(new_length_m)
        )
        updated_rocket, resize_result = update_rocket_motor_casing_length(
            rocket,
            resolved_length,
            mode=resolved_mode,
            material_density_kg_m3=resolved_density,
            motor_position_m=motor_position_m,
            grain_separation_m=grain_separation_m,
            internal_clearance_m=internal_clearance_m,
            wall_thickness_m=wall_thickness_m,
            fixed_hardware_mass_kg=fixed_hardware_mass_kg,
        )
        self.casing_scaling_mode = resolved_mode
        self.casing_density_kg_m3 = resolved_density
        self.last_casing_resize_result = resize_result
        if updated_rocket is rocket:
            return resize_result, False
        self.working_rocket_spec = updated_rocket
        self.is_dirty = True
        return resize_result, True

    def fixed_hardware_mass_kg(
        self,
        selected_rocket_id: str,
        selected_motor_id: str | None,
    ) -> float:
        """Return closures/nozzle mass implied by the active motor dry mass."""
        casing = self.ensure_working_rocket(selected_rocket_id, selected_motor_id).motor.casing
        return estimate_motor_casing_fixed_hardware_mass_kg(
            casing,
            material_density_kg_m3=self.casing_density_kg_m3,
        )

    def auto_size_motor_casing_wall(
        self,
        target_safety_factor: float | None,
        *,
        selected_rocket_id: str,
        selected_motor_id: str | None,
    ) -> RocketSpec:
        """Auto-size casing wall to the thinnest wall meeting target FS at peak P0."""
        target = (
            self.casing_target_safety_factor
            if target_safety_factor is None
            else float(target_safety_factor)
        )
        if target < DEFAULT_MIN_CASE_SAFETY_FACTOR:
            raise ValueError(
                f"FS alvo ({target:.2f}) deve ser >= FS mínimo do domínio "
                f"({DEFAULT_MIN_CASE_SAFETY_FACTOR:.2f}) para o motor check aprovar a carcaça."
            )
        updated_rocket = auto_size_rocket_motor_casing(
            self.ensure_working_rocket(selected_rocket_id, selected_motor_id),
            target,
            repo_root=Path(self.repo_root) if self.repo_root is not None else None,
        )
        self.casing_target_safety_factor = target
        self.working_rocket_spec = updated_rocket
        self.is_dirty = True
        return updated_rocket

    def restore_motor_casing_from_preset(
        self,
        *,
        catalog_state: CatalogState,
    ) -> RocketSpec:
        """Restore motor casing, grain separation, and motor position from catalog presets."""
        rocket = self.ensure_working_rocket(
            catalog_state.selected_rocket_id,
            catalog_state.selected_motor_id,
        )
        motor_id = catalog_state.selected_motor_id or rocket.motor.name
        preset_motor = load_motor_spec(motor_id, repo_root=self.repo_root)
        motor_pos_m = rocket.motor_position_m
        if (
            catalog_state.catalog
            and catalog_state.selected_rocket_id in catalog_state.catalog.rocket_presets
        ):
            rocket_preset = load_rocket_preset(
                catalog_state.selected_rocket_id, repo_root=self.repo_root
            )
            motor_pos_m = rocket_preset.motor_position_m
        restored_motor = rocket.motor.model_copy(
            update={
                "casing": preset_motor.casing,
                "grain_separation_m": preset_motor.grain_separation_m,
            }
        )
        updated_rocket = recalculate_rocket_structure(
            rocket.model_copy(
                update={
                    "motor": restored_motor,
                    "motor_position_m": motor_pos_m,
                }
            )
        )
        self.working_rocket_spec = updated_rocket
        self.is_dirty = True
        return updated_rocket

    def import_rasaero_csv(
        self,
        csv_content: str,
        filename: str = "rasaero.csv",
        *,
        alpha_deg: float = 0.0,
        selected_rocket_id: str,
        selected_motor_id: str | None,
    ) -> RocketSpec:
        """Install a RASAero II CSV as the session Cd source and remember it for alpha swaps."""
        updated = import_rasaero_drag_csv(
            self.ensure_working_rocket(selected_rocket_id, selected_motor_id),
            csv_content,
            filename,
            alpha_deg,
        )
        self.rasaero_csv_content = csv_content
        self.rasaero_csv_filename = filename
        self.rasaero_alpha_deg = alpha_deg
        self.rasaero_alpha_options = list_rasaero_csv_angles(csv_content, filename)
        self.rasaero_mach_range = (
            updated.power_off_drag.points[0][0],
            updated.power_off_drag.points[-1][0],
        )
        return self.update_working_rocket(updated)

    def set_rasaero_alpha(
        self,
        alpha_deg: float,
        *,
        selected_rocket_id: str,
        selected_motor_id: str | None,
    ) -> RocketSpec:
        """Re-import the session RASAero II CSV at another angle of attack."""
        if self.rasaero_csv_content is None:
            raise ValueError("Nenhum CSV do RASAero II importado nesta sessão.")
        return self.import_rasaero_csv(
            self.rasaero_csv_content,
            self.rasaero_csv_filename,
            alpha_deg=alpha_deg,
            selected_rocket_id=selected_rocket_id,
            selected_motor_id=selected_motor_id,
        )

    def set_working_drag_source(
        self,
        drag_source: DragSource,
        *,
        catalog_state: CatalogState,
    ) -> RocketSpec:
        """Switch active Cd source, materializing whichever curves that source needs."""
        if drag_source == "rasaero_csv":
            if self.rasaero_csv_content is None:
                raise ValueError(
                    "Importe um CSV do RASAero II antes de selecionar esta fonte."
                )
            return self.import_rasaero_csv(
                self.rasaero_csv_content,
                self.rasaero_csv_filename,
                alpha_deg=self.rasaero_alpha_deg,
                selected_rocket_id=catalog_state.selected_rocket_id,
                selected_motor_id=catalog_state.selected_motor_id,
            )
        rocket = self.ensure_working_rocket(
            catalog_state.selected_rocket_id,
            catalog_state.selected_motor_id,
        )
        if drag_source == "ork_sim":
            table = catalog_state.preset_ork_drag_table()
            if table is None:
                raise ValueError(
                    "Este foguete não tem curva de arrasto extraída de <flightdata> (.ork)."
                )
            power_off_drag, power_on_drag = table.to_specs()
            updated = rocket.model_copy(
                update={"power_off_drag": power_off_drag, "power_on_drag": power_on_drag}
            )
        elif drag_source == "legacy_csv":
            preset = load_rocket_preset(
                catalog_state.selected_rocket_id, repo_root=self.repo_root
            )
            updated = rocket.model_copy(
                update={
                    "power_off_drag": load_drag_curve_asset(
                        preset.power_off_drag_asset, repo_root=self.repo_root
                    ),
                    "power_on_drag": load_drag_curve_asset(
                        preset.power_on_drag_asset, repo_root=self.repo_root
                    ),
                }
            )
        else:
            updated = rocket
        updated = updated.model_copy(update={"drag_source": drag_source})
        if drag_source == "analytical":
            updated = with_analytical_drag(updated)
        return self.update_working_rocket(updated)

    def set_working_surface_finish(
        self,
        finish: SurfaceFinish,
        *,
        selected_rocket_id: str,
        selected_motor_id: str | None,
    ) -> RocketSpec:
        """Change surface roughness and refresh analytical drag immediately."""
        rocket = self.ensure_working_rocket(selected_rocket_id, selected_motor_id).model_copy(
            update={"surface_finish": finish}
        )
        if rocket.drag_source == "analytical":
            rocket = with_analytical_drag(rocket)
        return self.update_working_rocket(rocket)

    def preview_ork(
        self,
        source: bytes | str,
        *,
        base_motor_id: str,
        power_off_drag_asset: str,
        power_on_drag_asset: str,
    ) -> OrkImportSummary:
        """Parse and cache an OpenRocket .ork preview summary in editor state."""
        summary = preview_ork_import(
            source,
            base_motor_id=base_motor_id,
            power_off_drag_asset=power_off_drag_asset,
            power_on_drag_asset=power_on_drag_asset,
            repo_root=self.repo_root,
        )
        self.ork_preview_summary = summary
        return summary

    def import_ork(
        self,
        source: bytes | str,
        *,
        rocket_id: str,
        base_motor_id: str,
        power_off_drag_asset: str,
        power_on_drag_asset: str,
        rocket_name: str | None = None,
        overwrite: bool = False,
    ) -> OrkImportSummary:
        """Import and persist an OpenRocket .ork file via hefesto.services."""
        if self.working_rocket_spec is not None:
            self.baseline_blueprint_snapshot = self.working_rocket_spec
        summary = import_and_save_ork_rocket(
            source,
            rocket_id=rocket_id,
            base_motor_id=base_motor_id,
            power_off_drag_asset=power_off_drag_asset,
            power_on_drag_asset=power_on_drag_asset,
            rocket_name=rocket_name,
            overwrite=overwrite,
            repo_root=self.repo_root,
        )
        self.ork_preview_summary = summary
        return summary

    def set_air_brakes_hardware(
        self,
        hardware: AirBrakeHardwareSpec | None,
        *,
        selected_rocket_id: str,
        selected_motor_id: str | None,
    ) -> RocketSpec:
        """Install, update, or remove AirBrakeHardwareSpec on working_rocket_spec."""
        rocket = self.ensure_working_rocket(selected_rocket_id, selected_motor_id)
        updated = rocket.model_copy(update={"air_brakes": hardware})
        return self.update_working_rocket(updated)

    def ensure_air_brakes_hardware(
        self,
        *,
        selected_rocket_id: str,
        selected_motor_id: str | None,
    ) -> AirBrakeHardwareSpec:
        """Install a default AirBrakeHardwareSpec if absent and return it."""
        rocket = self.ensure_working_rocket(selected_rocket_id, selected_motor_id)
        if rocket.air_brakes is not None:
            return rocket.air_brakes
        default_hw = AirBrakeHardwareSpec(
            name="AirBrakes",
            reference_area_m2=0.012,
            override_rocket_drag=False,
            drag_model=AirBrakeAnalyticalDragSpec(),
            actuator=AirBrakeActuatorSpec(max_rate_per_s=2.0, dead_time_s=0.05, clamp=True),
        )
        self.set_air_brakes_hardware(
            default_hw,
            selected_rocket_id=selected_rocket_id,
            selected_motor_id=selected_motor_id,
        )
        return default_hw

    def import_air_brakes_csv(
        self,
        csv_content: str,
        filename: str = "air_brakes.csv",
        *,
        selected_rocket_id: str,
        selected_motor_id: str | None,
    ) -> RocketSpec:
        """Validate a 3D air-brake drag CSV via hefesto.services and bind it to hardware."""
        points = parse_air_brake_drag_csv(csv_content, source_name=filename)
        hardware = self.ensure_air_brakes_hardware(
            selected_rocket_id=selected_rocket_id,
            selected_motor_id=selected_motor_id,
        )
        updated_hw = hardware.model_copy(
            update={"drag_model": AirBrakeCsvTableDragSpec(points=points)}
        )
        self.air_brakes_csv_filename = filename
        self.air_brakes_csv_points = points
        return self.set_air_brakes_hardware(
            updated_hw,
            selected_rocket_id=selected_rocket_id,
            selected_motor_id=selected_motor_id,
        )

    def set_air_brakes_control(
        self,
        control: AirBrakeControlSpec | None,
    ) -> AirBrakeControlSpec | None:
        """Update mission-level AirBrakeControlSpec in session editor state."""
        self.air_brakes_control = control
        return control

    def set_show_air_brake_placement_overlay(self, visible: bool) -> bool:
        """Toggle air-brake exclusion/bay overlay on the 2D Blueprint and emit EDITOR."""
        self.show_air_brake_placement_overlay = visible
        self._emit_topics(StateTopic.EDITOR)
        return self.show_air_brake_placement_overlay

    @staticmethod
    def _move_linked_point_mass(
        rocket: RocketSpec,
        linked_id: str | None,
        new_position_m: float,
    ) -> RocketSpec:
        if not linked_id:
            return rocket
        cleaned = linked_id.strip()
        if not cleaned:
            return rocket
        lower = cleaned.lower()
        moved = False
        updated_components: list[RocketComponent] = []
        for idx, comp in enumerate(rocket.components):
            if (
                not moved
                and isinstance(comp, PointMassComponent)
                and (
                    comp.name == cleaned
                    or f"component:{idx}" == cleaned
                    or comp.name.lower() == lower
                )
            ):
                updated_components.append(comp.model_copy(update={"position_m": new_position_m}))
                moved = True
            else:
                updated_components.append(comp)
        if not moved:
            return rocket
        return recalculate_rocket_structure(
            rocket.model_copy(update={"components": tuple(updated_components)})
        )

    def set_air_brake_axial_position(
        self,
        axial_position_m: float | None,
        *,
        selected_rocket_id: str,
        selected_motor_id: str | None,
    ) -> RocketSpec:
        """Update air-brake axial station (and linked point mass atomically) and emit topics."""
        hardware = self.ensure_air_brakes_hardware(
            selected_rocket_id=selected_rocket_id,
            selected_motor_id=selected_motor_id,
        )
        rocket = self.ensure_working_rocket(selected_rocket_id, selected_motor_id)
        resolved_pos = None if axial_position_m is None else float(axial_position_m)
        updated_hw = hardware.model_copy(update={"axial_position_m": resolved_pos})
        updated_rocket = rocket.model_copy(update={"air_brakes": updated_hw})
        if resolved_pos is not None and updated_hw.linked_point_mass_id is not None:
            updated_rocket = self._move_linked_point_mass(
                updated_rocket,
                updated_hw.linked_point_mass_id,
                resolved_pos,
            )
        result = self.update_working_rocket(updated_rocket)
        self._emit_topics(StateTopic.EDITOR, StateTopic.SIMULATION)
        return result

    def set_air_brake_packaging(
        self,
        *,
        module_length_m: float | None = None,
        clearance_m: float | None = None,
        mass_kg: float | None = None,
        linked_point_mass_id: str | None = None,
        clear_linked_point_mass: bool = False,
        selected_rocket_id: str,
        selected_motor_id: str | None,
    ) -> RocketSpec:
        """Update air-brake module packaging dimensions/mass/link and emit topics."""
        hardware = self.ensure_air_brakes_hardware(
            selected_rocket_id=selected_rocket_id,
            selected_motor_id=selected_motor_id,
        )
        rocket = self.ensure_working_rocket(selected_rocket_id, selected_motor_id)
        updates: dict[str, object] = {}
        if module_length_m is not None:
            updates["module_length_m"] = float(module_length_m)
        if clearance_m is not None:
            updates["clearance_m"] = float(clearance_m)
        if mass_kg is not None:
            updates["mass_kg"] = float(mass_kg)
        if clear_linked_point_mass:
            updates["linked_point_mass_id"] = None
        elif linked_point_mass_id is not None:
            cleaned = linked_point_mass_id.strip()
            updates["linked_point_mass_id"] = cleaned or None
        updated_hw = AirBrakeHardwareSpec.model_validate({**hardware.model_dump(), **updates})
        updated_rocket = rocket.model_copy(update={"air_brakes": updated_hw})
        result = self.update_working_rocket(updated_rocket)
        self._emit_topics(StateTopic.EDITOR, StateTopic.SIMULATION)
        return result

    def apply_recommended_air_brake_position(
        self,
        kind: Literal["closest", "stabilizing"] = "closest",
        *,
        selected_rocket_id: str,
        selected_motor_id: str | None,
    ) -> AirBrakePlacementCandidate:
        """Apply the recommended burnout-CG air-brake station to working_rocket_spec."""
        self.ensure_air_brakes_hardware(
            selected_rocket_id=selected_rocket_id,
            selected_motor_id=selected_motor_id,
        )
        rocket = self.ensure_working_rocket(selected_rocket_id, selected_motor_id)
        report = analyze_working_air_brake_placement(rocket, motor=rocket.motor)
        candidate = (
            report.recommended_stabilizing
            if kind == "stabilizing"
            else report.recommended_closest
        )
        if candidate is None:
            raise ValueError(
                "Nenhuma baia livre disponível comporta o módulo de air brake "
                f"para o critério '{kind}'."
            )
        self.set_air_brake_axial_position(
            candidate.axial_position_m,
            selected_rocket_id=selected_rocket_id,
            selected_motor_id=selected_motor_id,
        )
        return candidate

    def sync_from_simulation_config(self, config: SimulationConfig) -> None:
        """Mirror scalar UI fields from an externally supplied SimulationConfig."""
        self.launch_config = config.mission.launch
        self.mass_mode = config.mass_mode
        self.fin_geometry_mode = config.fin_geometry_mode
        self.drag_factor = config.drag_factor
        self.thrust_factor = config.thrust_factor
        self.dry_mass_override_kg = config.mission.rocket.dry_mass_override_kg
        self.motor_overrides = config.motor_overrides
        self.output_selection = config.output_selection
        self.air_brakes_control = config.mission.air_brakes_control


__all__ = ["BlueprintViewMode", "RocketEditorState"]
