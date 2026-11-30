"""NiceGUI configuration panel for Air Brakes hardware (rocket) and control (mission)."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Literal

from nicegui import context, ui
from nicegui.events import GenericEventArguments, UploadEventArguments
from pydantic import ValidationError

from frontend.state.topics import StateTopic
from frontend.theme import (
    CLS_BANNER_FAIL,
    CLS_BANNER_OK,
    CLS_BANNER_WARN,
    CLS_CARD,
    CLS_CARD_MUTED,
    CLS_SCROLL_LIST,
    CLS_TEXT,
    CLS_TEXT_MUTED,
)

if TYPE_CHECKING:
    from frontend.state import AppState
from hefesto.domain import (
    AirBrakeActuatorSpec,
    AirBrakeAnalyticalDragSpec,
    AirBrakeConstantDragSpec,
    AirBrakeControlSpec,
    AirBrakeControlStrategy,
    AirBrakeCsvTableDragSpec,
    AirBrakeDragModel,
    AirBrakeHardwareSpec,
    ConstantDeploymentStrategy,
    PointMassComponent,
    ScheduledDeploymentStrategy,
    TargetApogeeStrategy,
)
from hefesto.services import analyze_working_air_brake_placement

AIR_BRAKE_DRAG_MODEL_OPTIONS: dict[str, str] = {
    "analytical": "Analítico (Placa Plana)",
    "constant": "Constante (Cd fixo)",
    "csv_table": "Tabela CSV 3D (deploy, mach, cd)",
}

AIR_BRAKE_STRATEGY_OPTIONS: dict[str, str] = {
    "constant": "Constante (abertura fixa)",
    "scheduled": "Programada (tempo × abertura)",
    "target_apogee": "Malha Fechada (alvo de apogeu)",
}

DEFAULT_SCHEDULED_POINTS: tuple[tuple[float, float], ...] = (
    (4.5, 0.0),
    (6.5, 0.8),
    (12.0, 0.2),
)


def _attach_client_cleanup(unsubscribe: Callable[[], None]) -> None:
    try:
        context.client.on_delete(unsubscribe)
    except RuntimeError:
        return


def format_scheduled_points(points: tuple[tuple[float, float], ...]) -> str:
    """Serialize scheduled (time_s, deployment_level) points for compact UI editing."""
    return "; ".join(f"{t_val:g}, {lvl:g}" for t_val, lvl in points)


def parse_scheduled_points(raw: str) -> tuple[tuple[float, float], ...]:
    """Parse 't, level; t, level' text into validated (time_s, deployment_level) pairs."""
    pairs: list[tuple[float, float]] = []
    for chunk in raw.split(";"):
        cleaned = chunk.strip()
        if not cleaned:
            continue
        parts = [part.strip() for part in cleaned.split(",")]
        if len(parts) != 2:
            raise ValueError(
                f"Ponto inválido {cleaned!r}. Use o formato 'tempo_s, abertura; ...'."
            )
        pairs.append((float(parts[0]), float(parts[1])))
    if not pairs:
        raise ValueError("Informe ao menos um ponto 'tempo_s, abertura'.")
    return tuple(pairs)


def default_air_brake_control() -> AirBrakeControlSpec:
    """Return default disabled AirBrakeControlSpec used when mission has none."""
    return AirBrakeControlSpec(
        enabled=False,
        sampling_rate_hz=20.0,
        time_overshoot=True,
        deploy_after_burnout_s=0.5,
        max_deploy_mach=0.85,
        min_deploy_altitude_m=0.0,
        strategy=ConstantDeploymentStrategy(deployment_level=0.5),
    )


def default_strategy_for_kind(
    kind: Literal["constant", "scheduled", "target_apogee"],
) -> AirBrakeControlStrategy:
    """Build a valid default AirBrakeControlStrategy for the selected kind."""
    if kind == "constant":
        return ConstantDeploymentStrategy(deployment_level=0.5)
    if kind == "scheduled":
        return ScheduledDeploymentStrategy(points=DEFAULT_SCHEDULED_POINTS)
    return TargetApogeeStrategy(
        target_apogee_m=3000.0,
        kp=0.015,
        ki=0.002,
        kd=0.0,
        deadband_m=2.0,
        integral_limit=1.0,
        retract_on_descent=True,
    )


def apply_air_brakes_hardware_change(
    state: AppState,
    hardware: AirBrakeHardwareSpec | None,
) -> None:
    """Update working rocket air-brake hardware via editor_state and emit state topics."""
    state.editor_state.set_air_brakes_hardware(
        hardware,
        selected_rocket_id=state.catalog_state.selected_rocket_id,
        selected_motor_id=state.catalog_state.selected_motor_id,
    )
    state.run_state.invalidate()
    state.run_state.clear_error()
    state.notify(StateTopic.EDITOR, StateTopic.SIMULATION)


def apply_air_brakes_control_change(
    state: AppState,
    control: AirBrakeControlSpec | None,
) -> None:
    """Update mission air-brake control via editor_state and emit state topics."""
    state.editor_state.set_air_brakes_control(control)
    state.run_state.invalidate()
    state.run_state.clear_error()
    state.notify(StateTopic.EDITOR, StateTopic.SIMULATION)


def import_air_brakes_csv_into_state(
    state: AppState,
    csv_content: str,
    filename: str = "air_brakes.csv",
) -> None:
    """Validate and bind a 3D air-brake drag CSV via editor_state and emit state topics."""
    state.editor_state.import_air_brakes_csv(
        csv_content,
        filename,
        selected_rocket_id=state.catalog_state.selected_rocket_id,
        selected_motor_id=state.catalog_state.selected_motor_id,
    )
    state.run_state.invalidate()
    state.run_state.clear_error()
    state.notify(StateTopic.EDITOR, StateTopic.SIMULATION)


def _switch_drag_model_kind(
    state: AppState,
    hardware: AirBrakeHardwareSpec,
    kind: str,
) -> AirBrakeDragModel:
    if kind == "constant":
        return AirBrakeConstantDragSpec(cd=1.28)
    if kind == "analytical":
        return AirBrakeAnalyticalDragSpec()
    if kind == "csv_table":
        points = state.editor_state.air_brakes_csv_points
        if not points and isinstance(hardware.drag_model, AirBrakeCsvTableDragSpec):
            points = hardware.drag_model.points
        if points:
            return AirBrakeCsvTableDragSpec(points=points)
        # Provide minimal valid 2x2 placeholder table until the user uploads a CSV.
        return AirBrakeCsvTableDragSpec(
            points=(
                (0.0, 0.0, 0.0),
                (0.0, 1.0, 0.0),
                (1.0, 0.0, 1.28),
                (1.0, 1.0, 1.28),
            )
        )
    raise ValueError(f"Modelo de arrasto de air brake inválido: {kind!r}")


def render_air_brakes_panel(state: AppState) -> ui.column:
    """Render Air Brakes hardware (rocket) and control (mission) configuration panel."""
    state.editor_state.bind_topic_notifier(state.notify)
    root = ui.column().classes("w-full gap-3")

    @ui.refreshable
    def render_body() -> None:
        rocket = state.editor_state.ensure_working_rocket(
            state.catalog_state.selected_rocket_id,
            state.catalog_state.selected_motor_id,
        )
        hardware = rocket.air_brakes
        control = state.editor_state.air_brakes_control or default_air_brake_control()

        # ------------------------------------------------------------------
        # 1. Hardware (Rocket)
        # ------------------------------------------------------------------
        with ui.card().classes(f"w-full p-4 shadow-sm {CLS_CARD}"):
            with ui.row().classes("w-full items-center justify-between flex-wrap gap-2 mb-2"):
                ui.label("Hardware de Air Brakes (no Foguete)").classes(
                    f"text-base font-semibold {CLS_TEXT}"
                )
                ui.badge(
                    "Instalado" if hardware is not None else "Removido",
                    color="positive" if hardware is not None else "grey",
                )

            def _on_toggle_hardware(installed: bool) -> None:
                if installed:
                    hw = state.editor_state.ensure_air_brakes_hardware(
                        selected_rocket_id=state.catalog_state.selected_rocket_id,
                        selected_motor_id=state.catalog_state.selected_motor_id,
                    )
                    apply_air_brakes_hardware_change(state, hw)
                else:
                    apply_air_brakes_hardware_change(state, None)
                    if (
                        state.editor_state.air_brakes_control is not None
                        and state.editor_state.air_brakes_control.enabled
                    ):
                        apply_air_brakes_control_change(
                            state,
                            state.editor_state.air_brakes_control.model_copy(
                                update={"enabled": False}
                            ),
                        )

            ui.switch(
                "Instalar Air Brakes neste foguete",
                value=hardware is not None,
                on_change=lambda e: _on_toggle_hardware(bool(e.value)),
            )

            if hardware is not None:
                with ui.grid(columns=4).classes(
                    "w-full gap-3 grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 mt-2"
                ):
                    name_in = ui.input(label="Nome", value=hardware.name).classes("w-full")
                    area_in = ui.number(
                        label="Área de Referência (m²)",
                        value=hardware.reference_area_m2,
                        min=0.0001,
                        step=0.001,
                        format="%.5f",
                    ).classes("w-full")
                    rate_in = ui.number(
                        label="Taxa Máx. Slew Rate (1/s)",
                        value=hardware.actuator.max_rate_per_s,
                        min=0.05,
                        step=0.25,
                        format="%.2f",
                    ).classes("w-full")
                    dead_in = ui.number(
                        label="Dead Time / Latência (s)",
                        value=hardware.actuator.dead_time_s,
                        min=0.0,
                        step=0.01,
                        format="%.3f",
                    ).classes("w-full")

                with ui.row().classes("w-full items-center gap-4 mt-2 flex-wrap"):
                    override_sw = ui.switch(
                        "Substituir arrasto do foguete (override_rocket_drag)",
                        value=hardware.override_rocket_drag,
                    )
                    clamp_sw = ui.switch(
                        "Limitar abertura em [0, 1] (clamp)",
                        value=hardware.actuator.clamp,
                    )

                ui.separator().classes("my-2")

                def _on_drag_kind_change(new_kind: str) -> None:
                    try:
                        new_model = _switch_drag_model_kind(state, hardware, new_kind)
                        apply_air_brakes_hardware_change(
                            state, hardware.model_copy(update={"drag_model": new_model})
                        )
                    except (ValidationError, ValueError) as exc:
                        ui.notify(f"Erro ao trocar modelo de arrasto: {exc}", type="negative")

                ui.select(
                    options=AIR_BRAKE_DRAG_MODEL_OPTIONS,
                    value=hardware.drag_model.kind,
                    label="Modelo de Arrasto do Air Brake",
                    on_change=lambda e: _on_drag_kind_change(str(e.value)),
                ).classes("w-full md:w-96")

                cd_const_in: ui.number | None = None
                cd_max_in: ui.number | None = None
                comp_in: ui.number | None = None

                if isinstance(hardware.drag_model, AirBrakeConstantDragSpec):
                    cd_const_in = ui.number(
                        label="Cd Constante (-)",
                        value=hardware.drag_model.cd,
                        min=0.0,
                        step=0.05,
                        format="%.3f",
                    ).classes("w-48 mt-2")
                elif isinstance(hardware.drag_model, AirBrakeAnalyticalDragSpec):
                    with ui.row().classes("w-full gap-3 mt-2 flex-wrap"):
                        cd_max_in = ui.number(
                            label="Cd Máximo (placa plena)",
                            value=hardware.drag_model.cd_max,
                            min=0.01,
                            step=0.05,
                            format="%.3f",
                        ).classes("w-48")
                        comp_in = ui.number(
                            label="Fator de Compressibilidade",
                            value=hardware.drag_model.compressibility_factor,
                            min=0.0,
                            step=0.05,
                            format="%.3f",
                        ).classes("w-48")
                elif isinstance(hardware.drag_model, AirBrakeCsvTableDragSpec):
                    async def _handle_csv_upload(event: UploadEventArguments) -> None:
                        try:
                            raw = await event.file.read()
                            text = raw.decode("utf-8-sig", errors="replace")
                            import_air_brakes_csv_into_state(state, text, event.file.name)
                            ui.notify(
                                f"CSV 3D '{event.file.name}' carregado "
                                f"({len(state.editor_state.air_brakes_csv_points)} pontos).",
                                type="positive",
                            )
                        except (ValidationError, ValueError) as exc:
                            ui.notify(f"CSV 3D de Air Brake inválido: {exc}", type="negative")

                    with ui.column().classes("w-full gap-1 mt-2"):
                        ui.upload(
                            label="Upload CSV 3D (deployment_level, mach, cd)",
                            auto_upload=True,
                            on_upload=_handle_csv_upload,
                        ).props('accept=".csv"').classes("w-full")
                        csv_name = state.editor_state.air_brakes_csv_filename
                        point_count = len(hardware.drag_model.points)
                        if csv_name:
                            ui.label(
                                f"CSV carregado: {csv_name} ({point_count} pontos validados)"
                            ).classes("text-xs text-emerald-700 font-medium")
                        else:
                            ui.label(
                                f"Tabela em memória ativa ({point_count} pontos). "
                                "Envie um .csv 3D para substituir."
                            ).classes(f"text-xs {CLS_TEXT_MUTED}")

                def _apply_hardware() -> None:
                    try:
                        drag_model: AirBrakeDragModel = hardware.drag_model
                        if isinstance(drag_model, AirBrakeConstantDragSpec) and cd_const_in:
                            drag_model = AirBrakeConstantDragSpec(
                                cd=float(cd_const_in.value or 0.0)
                            )
                        elif (
                            isinstance(drag_model, AirBrakeAnalyticalDragSpec)
                            and cd_max_in
                            and comp_in
                        ):
                            drag_model = drag_model.model_copy(
                                update={
                                    "cd_max": float(cd_max_in.value or 1.28),
                                    "compressibility_factor": float(comp_in.value or 0.0),
                                }
                            )
                        updated_hw = AirBrakeHardwareSpec(
                            name=(name_in.value or "AirBrakes").strip(),
                            reference_area_m2=float(area_in.value or 0.012),
                            override_rocket_drag=bool(override_sw.value),
                            drag_model=drag_model,
                            actuator=AirBrakeActuatorSpec(
                                max_rate_per_s=float(rate_in.value or 2.0),
                                dead_time_s=float(dead_in.value or 0.0),
                                clamp=bool(clamp_sw.value),
                            ),
                            axial_position_m=hardware.axial_position_m,
                            module_length_m=hardware.module_length_m,
                            clearance_m=hardware.clearance_m,
                            mass_kg=hardware.mass_kg,
                            linked_point_mass_id=hardware.linked_point_mass_id,
                        )
                        apply_air_brakes_hardware_change(state, updated_hw)
                        ui.notify("Hardware de Air Brakes atualizado.", type="positive")
                    except (ValidationError, ValueError) as exc:
                        ui.notify(f"Hardware inválido: {exc}", type="negative")

                ui.button("Aplicar Hardware", icon="check", on_click=_apply_hardware).props(
                    "outline color=primary size=sm"
                ).classes("mt-3")

        # ------------------------------------------------------------------
        # 1B. Assistente de Posicionamento (CG sem Propelente)
        # ------------------------------------------------------------------
        if hardware is not None:
            report = analyze_working_air_brake_placement(rocket, motor=rocket.motor)
            cur_eval = report.current_evaluation
            rec_closest = report.recommended_closest
            rec_stab = report.recommended_stabilizing
            default_pos = (
                hardware.axial_position_m
                if hardware.axial_position_m is not None
                else (
                    rec_closest.axial_position_m
                    if rec_closest is not None
                    else report.burnout_cg_m
                )
            )
            slider_min = round(report.fuselage_start_m, 3)
            slider_max = round(max(report.fuselage_end_m, slider_min + 0.05), 3)
            slider_val = round(min(slider_max, max(slider_min, default_pos)), 3)

            with ui.card().classes(f"w-full p-4 shadow-sm {CLS_CARD}"):
                with ui.row().classes("w-full items-center justify-between flex-wrap gap-2 mb-2"):
                    ui.label("Assistente de Posicionamento (CG sem Propelente)").classes(
                        f"text-base font-semibold {CLS_TEXT}"
                    )
                    ui.switch(
                        "Exibir mapa de zonas no Blueprint",
                        value=state.editor_state.show_air_brake_placement_overlay,
                        on_change=lambda e: state.editor_state.set_show_air_brake_placement_overlay(
                            bool(e.value)
                        ),
                    )

                pm_options: dict[str, str] = {"": "Nenhuma (massa própria)"}
                for comp in rocket.components:
                    if isinstance(comp, PointMassComponent):
                        pm_options[comp.name] = (
                            f"{comp.name} ({comp.mass_kg:.3f} kg @ {comp.position_m:.3f} m)"
                        )
                linked_val = hardware.linked_point_mass_id or ""
                if linked_val and linked_val not in pm_options:
                    pm_options[linked_val] = linked_val

                with ui.row().classes("w-full items-center gap-3 flex-wrap"):
                    ui.label(
                        f"Estação axial x_ab [{slider_min:.3f} – {slider_max:.3f} m]:"
                    ).classes(f"text-xs {CLS_TEXT_MUTED}")
                    pos_slider = ui.slider(
                        min=slider_min,
                        max=slider_max,
                        step=0.005,
                        value=slider_val,
                    ).classes("flex-1 min-w-48")
                    pos_num = ui.number(
                        label="Posição Axial x_ab (m)",
                        value=slider_val,
                        min=0.0,
                        step=0.005,
                        format="%.3f",
                    ).classes("w-44")

                def _commit_axial_pos(raw_val: object) -> None:
                    if raw_val is None or isinstance(raw_val, bool):
                        return
                    try:
                        val_m = float(str(raw_val))
                        state.editor_state.set_air_brake_axial_position(
                            val_m,
                            selected_rocket_id=state.catalog_state.selected_rocket_id,
                            selected_motor_id=state.catalog_state.selected_motor_id,
                        )
                        state.run_state.invalidate()
                        state.run_state.clear_error()
                    except (ValidationError, ValueError) as exc:
                        ui.notify(f"Posição axial inválida: {exc}", type="negative")

                def _on_slider_change(e: GenericEventArguments) -> None:
                    val = e.args
                    if isinstance(val, (int, float)):
                        pos_num.value = round(float(val), 3)
                        _commit_axial_pos(float(val))

                pos_slider.on("change", _on_slider_change, throttle=0.1)
                pos_num.on("change", lambda e: _commit_axial_pos(e.value))

                with ui.grid(columns=4).classes(
                    "w-full gap-3 grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 mt-2"
                ):
                    mod_len_in = ui.number(
                        label="Comprimento do Módulo (m)",
                        value=hardware.module_length_m,
                        min=0.01,
                        step=0.01,
                        format="%.3f",
                    ).classes("w-full")
                    clearance_in = ui.number(
                        label="Folga Axial (m)",
                        value=hardware.clearance_m,
                        min=0.0,
                        step=0.005,
                        format="%.3f",
                    ).classes("w-full")
                    mass_in = ui.number(
                        label="Massa do Módulo (kg)",
                        value=hardware.mass_kg,
                        min=0.0,
                        step=0.05,
                        format="%.3f",
                    ).classes("w-full")
                    linked_pm_sel = ui.select(
                        options=pm_options,
                        value=linked_val,
                        label="Vincular a Massa Pontual",
                    ).classes("w-full")

                def _apply_packaging() -> None:
                    try:
                        chosen_link = str(linked_pm_sel.value or "").strip()
                        state.editor_state.set_air_brake_packaging(
                            module_length_m=float(mod_len_in.value or 0.12),
                            clearance_m=float(clearance_in.value or 0.0),
                            mass_kg=float(mass_in.value or 0.0),
                            linked_point_mass_id=chosen_link or None,
                            clear_linked_point_mass=not bool(chosen_link),
                            selected_rocket_id=state.catalog_state.selected_rocket_id,
                            selected_motor_id=state.catalog_state.selected_motor_id,
                        )
                        state.run_state.invalidate()
                        state.run_state.clear_error()
                        ui.notify("Empacotamento de Air Brake atualizado.", type="positive")
                    except (ValidationError, ValueError) as exc:
                        ui.notify(f"Empacotamento inválido: {exc}", type="negative")

                def _apply_recommended(kind: Literal["closest", "stabilizing"]) -> None:
                    try:
                        cand = state.editor_state.apply_recommended_air_brake_position(
                            kind,
                            selected_rocket_id=state.catalog_state.selected_rocket_id,
                            selected_motor_id=state.catalog_state.selected_motor_id,
                        )
                        state.run_state.invalidate()
                        state.run_state.clear_error()
                        ui.notify(
                            f"Posição aplicada: x_ab = {cand.axial_position_m:.3f} m "
                            f"(Δ = {cand.offset_from_burnout_cg_m * 1000.0:+.1f} mm).",
                            type="positive",
                        )
                    except (ValidationError, ValueError) as exc:
                        ui.notify(str(exc), type="warning")

                with ui.row().classes("w-full items-center gap-2 mt-2 flex-wrap"):
                    ui.button(
                        "Aplicar Empacotamento",
                        icon="tune",
                        on_click=_apply_packaging,
                    ).props("outline color=primary size=sm")
                    btn_closest = ui.button(
                        "Aplicar Mais Perto do CG Seco",
                        icon="my_location",
                        on_click=lambda: _apply_recommended("closest"),
                    ).props("unelevated color=primary size=sm")
                    if rec_closest is None:
                        btn_closest.disable()
                    btn_stab = ui.button(
                        "Aplicar Mais Perto Estabilizador (Atrás do CG)",
                        icon="shield",
                        on_click=lambda: _apply_recommended("stabilizing"),
                    ).props("outline color=secondary size=sm")
                    if rec_stab is None:
                        btn_stab.disable()

                # Real-time placement summary card
                active_eval = cur_eval or rec_closest
                with ui.card().classes(f"w-full p-3 mt-2 {CLS_CARD_MUTED}"):
                    with ui.row().classes("w-full items-center justify-between flex-wrap gap-2"):
                        ui.label(
                            f"CG de burnout (sem propelente): {report.burnout_cg_m:.3f} m"
                        ).classes(f"text-xs font-semibold {CLS_TEXT}")
                        if active_eval is not None:
                            status_txt = "Válida" if active_eval.is_valid else "Colisão"
                            status_color = "positive" if active_eval.is_valid else "negative"
                            ui.badge(status_txt, color=status_color)

                    if active_eval is not None:
                        cp_txt = (
                            f"{report.cp_axial_m:.3f} m"
                            if report.cp_axial_m is not None
                            else "N/D"
                        )
                        sm_b_txt = (
                            f"{active_eval.burnout_static_margin_cal:.2f} cal"
                            if active_eval.burnout_static_margin_cal is not None
                            else "N/D"
                        )
                        sm_l_txt = (
                            f"{active_eval.loaded_static_margin_cal:.2f} cal"
                            if active_eval.loaded_static_margin_cal is not None
                            else "N/D"
                        )
                        delta_mm = active_eval.offset_from_burnout_cg_m * 1000.0
                        ui.label(
                            f"Posição atual: {active_eval.axial_position_m:.3f} m · "
                            f"Δx até CG seco: {delta_mm:+.1f} mm "
                            f"({active_eval.offset_from_burnout_cg_cal:+.2f} cal) · "
                            f"CP (Barrowman): {cp_txt} · "
                            f"Margem Estática: seco {sm_b_txt} / carregado {sm_l_txt}"
                        ).classes(f"text-xs {CLS_TEXT_MUTED} mt-1")

                # Free bays list
                if report.free_bays:
                    with ui.column().classes(f"w-full gap-1 mt-2 {CLS_SCROLL_LIST}"):
                        ui.label(
                            f"Baias livres encontradas ({len(report.free_bays)}):"
                        ).classes(f"text-xs font-semibold {CLS_TEXT}")
                        for bay in report.free_bays:
                            ui.label(
                                f"• {bay.bay_id}: [{bay.x_start_m:.3f}, {bay.x_end_m:.3f}] m "
                                f"(L={bay.length_m * 1000.0:.0f} mm · centro útil "
                                f"[{bay.usable_center_min_m:.3f}, {bay.usable_center_max_m:.3f}] m)"
                            ).classes(f"text-xs {CLS_TEXT_MUTED}")
                else:
                    with ui.row().classes(
                        f"w-full items-center gap-2 mt-2 p-2 rounded {CLS_BANNER_FAIL}"
                    ):
                        ui.icon("block")
                        ui.label(
                            "Nenhuma baia livre comporta o módulo com o comprimento e folga atuais."
                        ).classes("text-xs font-medium")

                if active_eval is not None and active_eval.warnings:
                    banner_cls = CLS_BANNER_FAIL if not active_eval.is_valid else CLS_BANNER_WARN
                    with ui.column().classes(f"w-full gap-1 mt-2 p-2 rounded {banner_cls}"):
                        for warn in active_eval.warnings:
                            ui.label(f"• {warn}").classes("text-xs font-medium")
                elif active_eval is not None and active_eval.is_valid:
                    with ui.row().classes(
                        f"w-full items-center gap-2 mt-2 p-2 rounded {CLS_BANNER_OK}"
                    ):
                        ui.icon("check_circle")
                        ui.label(
                            "Estação livre de colisões e sem alertas aerodinâmicos ativos."
                        ).classes("text-xs font-medium")

        # ------------------------------------------------------------------
        # 2. Control (Mission)
        # ------------------------------------------------------------------
        with ui.card().classes(f"w-full p-4 shadow-sm {CLS_CARD}"):
            with ui.row().classes("w-full items-center justify-between flex-wrap gap-2 mb-2"):
                ui.label("Controle de Air Brakes (na Missão)").classes(
                    f"text-base font-semibold {CLS_TEXT}"
                )
                ui.badge(
                    f"Ativo ({control.strategy.kind})" if control.enabled else "Desativado",
                    color="primary" if control.enabled else "grey",
                )

            def _on_toggle_control(enabled: bool) -> None:
                updated = control.model_copy(update={"enabled": enabled})
                apply_air_brakes_control_change(state, updated)

            ui.switch(
                "Ativar controle de Air Brakes na simulação",
                value=control.enabled,
                on_change=lambda e: _on_toggle_control(bool(e.value)),
            )

            if control.enabled and hardware is None:
                with ui.row().classes(
                    f"w-full items-center gap-2 mt-2 p-2 rounded {CLS_BANNER_WARN}"
                ):
                    ui.icon("warning_amber")
                    ui.label(
                        "Controle ativado sem hardware instalado no foguete: "
                        "instale o Air Brake acima antes de simular."
                    ).classes("text-xs font-medium")

            if control.enabled:
                with ui.grid(columns=4).classes(
                    "w-full gap-3 grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 mt-2"
                ):
                    rate_hz_in = ui.number(
                        label="Taxa de Amostragem (Hz)",
                        value=control.sampling_rate_hz,
                        min=1.0,
                        step=5.0,
                        format="%.1f",
                    ).classes("w-full")
                    after_burn_in = ui.number(
                        label="Atraso pós-burnout (s)",
                        value=control.deploy_after_burnout_s,
                        min=0.0,
                        step=0.1,
                        format="%.2f",
                    ).classes("w-full")
                    max_mach_in = ui.number(
                        label="Mach Máx. de Abertura",
                        value=control.max_deploy_mach,
                        min=0.05,
                        step=0.05,
                        format="%.2f",
                    ).classes("w-full")
                    min_alt_in = ui.number(
                        label="Altitude Mín. AGL (m)",
                        value=control.min_deploy_altitude_m,
                        min=0.0,
                        step=25.0,
                        format="%.1f",
                    ).classes("w-full")

                overshoot_sw = ui.switch(
                    "Permitir time_overshoot no integrador ODE",
                    value=control.time_overshoot,
                ).classes("mt-1")

                ui.separator().classes("my-2")

                def _on_strategy_kind_change(kind_raw: str) -> None:
                    kind: Literal["constant", "scheduled", "target_apogee"]
                    if kind_raw == "scheduled":
                        kind = "scheduled"
                    elif kind_raw == "target_apogee":
                        kind = "target_apogee"
                    else:
                        kind = "constant"
                    new_strat = default_strategy_for_kind(kind)
                    apply_air_brakes_control_change(
                        state, control.model_copy(update={"strategy": new_strat})
                    )

                ui.select(
                    options=AIR_BRAKE_STRATEGY_OPTIONS,
                    value=control.strategy.kind,
                    label="Estratégia de Controle",
                    on_change=lambda e: _on_strategy_kind_change(str(e.value)),
                ).classes("w-full md:w-96")

                const_lvl_in: ui.number | None = None
                sched_pts_in: ui.input | None = None
                target_apo_in: ui.number | None = None
                kp_in: ui.number | None = None
                ki_in: ui.number | None = None
                kd_in: ui.number | None = None
                deadband_in: ui.number | None = None
                int_lim_in: ui.number | None = None
                retract_sw: ui.switch | None = None

                if isinstance(control.strategy, ConstantDeploymentStrategy):
                    const_lvl_in = ui.number(
                        label="Nível de Abertura [0.0 – 1.0]",
                        value=control.strategy.deployment_level,
                        min=0.0,
                        max=1.0,
                        step=0.05,
                        format="%.2f",
                    ).classes("w-56 mt-2")
                elif isinstance(control.strategy, ScheduledDeploymentStrategy):
                    sched_pts_in = ui.input(
                        label="Pontos Tempo (s), Abertura [0..1] (ex.: 4.5, 0.0; 6.5, 0.8)",
                        value=format_scheduled_points(control.strategy.points),
                    ).classes("w-full mt-2")
                elif isinstance(control.strategy, TargetApogeeStrategy):
                    with ui.grid(columns=3).classes(
                        "w-full gap-3 grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 mt-2"
                    ):
                        target_apo_in = ui.number(
                            label="Apogeu Alvo AGL (m)",
                            value=control.strategy.target_apogee_m,
                            min=10.0,
                            step=50.0,
                            format="%.1f",
                        ).classes("w-full")
                        kp_in = ui.number(
                            label="Ganho Kp (1/m)",
                            value=control.strategy.kp,
                            min=0.0001,
                            step=0.002,
                            format="%.4f",
                        ).classes("w-full")
                        ki_in = ui.number(
                            label="Ganho Ki (1/(m·s))",
                            value=control.strategy.ki,
                            min=0.0,
                            step=0.001,
                            format="%.4f",
                        ).classes("w-full")
                        kd_in = ui.number(
                            label="Ganho Kd (s/m)",
                            value=control.strategy.kd,
                            min=0.0,
                            step=0.001,
                            format="%.4f",
                        ).classes("w-full")
                        deadband_in = ui.number(
                            label="Deadband (m)",
                            value=control.strategy.deadband_m,
                            min=0.0,
                            step=0.5,
                            format="%.1f",
                        ).classes("w-full")
                        int_lim_in = ui.number(
                            label="Limite Anti-Windup",
                            value=control.strategy.integral_limit,
                            min=0.0,
                            step=0.1,
                            format="%.2f",
                        ).classes("w-full")
                    retract_sw = ui.switch(
                        "Retrair freios na descida (Vz <= 0)",
                        value=control.strategy.retract_on_descent,
                    ).classes("mt-1")

                def _apply_control() -> None:
                    try:
                        strategy: AirBrakeControlStrategy
                        if (
                            isinstance(control.strategy, ConstantDeploymentStrategy)
                            and const_lvl_in is not None
                        ):
                            strategy = ConstantDeploymentStrategy(
                                deployment_level=float(const_lvl_in.value or 0.0)
                            )
                        elif (
                            isinstance(control.strategy, ScheduledDeploymentStrategy)
                            and sched_pts_in is not None
                        ):
                            strategy = ScheduledDeploymentStrategy(
                                points=parse_scheduled_points(sched_pts_in.value or "")
                            )
                        elif (
                            isinstance(control.strategy, TargetApogeeStrategy)
                            and target_apo_in is not None
                            and kp_in is not None
                            and ki_in is not None
                            and kd_in is not None
                            and deadband_in is not None
                            and int_lim_in is not None
                            and retract_sw is not None
                        ):
                            strategy = TargetApogeeStrategy(
                                target_apogee_m=float(target_apo_in.value or 3000.0),
                                kp=float(kp_in.value or 0.015),
                                ki=float(ki_in.value or 0.0),
                                kd=float(kd_in.value or 0.0),
                                deadband_m=float(deadband_in.value or 2.0),
                                integral_limit=float(int_lim_in.value or 1.0),
                                retract_on_descent=bool(retract_sw.value),
                            )
                        else:
                            strategy = control.strategy

                        updated_ctrl = AirBrakeControlSpec(
                            enabled=True,
                            sampling_rate_hz=float(rate_hz_in.value or 20.0),
                            time_overshoot=bool(overshoot_sw.value),
                            deploy_after_burnout_s=float(after_burn_in.value or 0.0),
                            max_deploy_mach=float(max_mach_in.value or 0.85),
                            min_deploy_altitude_m=float(min_alt_in.value or 0.0),
                            strategy=strategy,
                        )
                        apply_air_brakes_control_change(state, updated_ctrl)
                        ui.notify("Controle de Air Brakes atualizado.", type="positive")
                    except (ValidationError, ValueError) as exc:
                        ui.notify(f"Controle inválido: {exc}", type="negative")

                ui.button("Aplicar Controle", icon="check", on_click=_apply_control).props(
                    "outline color=primary size=sm"
                ).classes("mt-3")

    with root:
        render_body()

    def _refresh_body() -> None:
        render_body.refresh()

    unsub = state.subscribe(
        _refresh_body,
        topics={StateTopic.EDITOR},
        is_alive=lambda: not root.is_deleted,
    )
    _attach_client_cleanup(unsub)
    return root


__all__ = [
    "AIR_BRAKE_DRAG_MODEL_OPTIONS",
    "AIR_BRAKE_STRATEGY_OPTIONS",
    "DEFAULT_SCHEDULED_POINTS",
    "apply_air_brakes_control_change",
    "apply_air_brakes_hardware_change",
    "default_air_brake_control",
    "default_strategy_for_kind",
    "format_scheduled_points",
    "import_air_brakes_csv_into_state",
    "parse_scheduled_points",
    "render_air_brakes_panel",
]
