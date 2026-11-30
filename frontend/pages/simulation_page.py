"""Simulation configuration, cpu_bound 6-DOF execution, and telemetry page."""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import Literal

from nicegui import context, run, ui
from pydantic import ValidationError

from frontend.components import (
    BALLISTICS_METRIC_CATALOG,
    parse_override_value,
    render_air_brakes_panel,
    render_alerts_banner,
    render_ballistics_metrics_cards,
    render_execution_audit_panel,
    render_flight_metrics_cards,
    render_flight_safety_panel,
    render_metric_selector,
    render_motor_import_dialog,
    render_motor_overrides_editor,
    render_safety_panel,
    render_simulation_metrics_summary,
    render_telemetry_tabs,
)
from frontend.state import AppState, StateTopic
from frontend.state.run_state import classify_run_error
from frontend.theme import (
    CLS_BANNER_INFO,
    CLS_BANNER_WARN,
    CLS_CARD,
    CLS_CARD_MUTED,
    CLS_EXPANSION,
    CLS_TEXT,
    CLS_TEXT_MUTED,
)
from hefesto.domain import (
    BallisticsResult,
    FinGeometryMode,
    FlightSafetyStatus,
    MassMode,
    OutputSelection,
    SafetyReport,
    SimulationResult,
)
from hefesto.services import (
    DEFAULT_MOTOR_ID,
    ServiceAlert,
    SimulationServiceError,
    evaluate_simulation_flight_safety,
    list_limits,
    run_ballistics_check,
    run_deterministic,
)

_MASS_MODE_OPTIONS: dict[MassMode, str] = {
    "calculated": "Calculada (componentes)",
    "measured": "Medida (override manual)",
}

_FIN_MODE_OPTIONS: dict[FinGeometryMode, str] = {
    "freeform": "Freeform (tabela geométrica)",
    "trapezoidal": "Trapezoidal (root/tip/sweep)",
}

_ODE_SOLVER_OPTIONS: tuple[Literal["LSODA", "RK45", "DOP853"], ...] = (
    "LSODA",
    "RK45",
    "DOP853",
)

_OUTPUT_FIELD_LABELS: tuple[tuple[str, str], ...] = (
    ("x", "X Leste (m)"),
    ("y", "Y Norte (m)"),
    ("altitude_agl", "Altitude AGL (m)"),
    ("speed", "Velocidade Total (m/s)"),
    ("vertical_velocity", "Velocidade Vertical (m/s)"),
    ("acceleration", "Aceleração (m/s²)"),
    ("mach", "Mach (-)"),
    ("cg", "Centro de Gravidade (m)"),
    ("cp", "Centro de Pressão (m)"),
    ("static_margin", "Margem Estática (cal)"),
    ("drag", "Arrasto (N)"),
    ("thrust", "Empuxo (N)"),
    ("air_brakes", "Air Brakes (abertura e Cd)"),
)


def build_simulation_error_state(
    exc: Exception,
) -> tuple[str, str, tuple[ServiceAlert, ...]]:
    """Classify domain/service/atmosphere/subprocess exceptions into UI stage, message, alerts."""
    if isinstance(exc, run.SubprocessException):
        orig_type = str(exc.original_type)
        orig_msg = str(exc.original_message)
        orig_tb = str(exc.original_traceback)
        if orig_type == "GeometryValidationError":
            return ("geometry", orig_msg, ())
        if orig_type == "FileNotFoundError":
            lowered = orig_msg.lower()
            if "atmosphere" in lowered or ".nc" in lowered:
                return (
                    "flight",
                    f"Arquivo atmosférico NetCDF (.nc) ausente — simulação bloqueada "
                    f"(sem fallback ISA): {orig_msg}",
                    (),
                )
            return ("validation", f"Asset obrigatório ausente: {orig_msg}", ())
        if orig_type == "MotorBallisticsError":
            return ("ballistics", orig_msg, ())
        if orig_type == "SimulationServiceError":
            stage = (
                "ballistics"
                if "run_openmotor" in orig_tb or "ballistics" in orig_tb
                else "flight"
            )
            return (stage, orig_msg, ())
        if orig_type in {"ValidationError", "ValueError"}:
            return ("validation", orig_msg, ())
        return ("simulation", f"{orig_type}: {orig_msg}", ())

    return classify_run_error(exc)


async def execute_simulation_async(state: AppState) -> SimulationResult | None:
    """Compose SimulationConfig and execute run_deterministic via nicegui.run.cpu_bound."""
    token = state.run_state.begin_run(
        status_message="Executando simulação 6-DOF em processo isolado..."
    )
    state.notify(StateTopic.SIMULATION)

    try:
        target_config = state.compose_config()
        signature = state.simulation_signature()
        result = await run.cpu_bound(
            run_deterministic,
            target_config,
            state.repo_root,
            capture_trace=state.run_state.capture_trace_enabled,
        )
        committed = state.run_state.commit_simulation_result(
            result,
            config=target_config,
            expected_signature=signature,
            current_signature=state.simulation_signature(),
            token=token,
        )
        if not committed:
            ui.notify(
                "A configuração mudou durante a execução: o resultado foi descartado. "
                "Execute novamente.",
                type="warning",
            )
            return None
        state.notify(StateTopic.SIMULATION)
        if state.auto_save_runs:
            state.save_current_run()
        return result
    except Exception as exc:
        stage, message, alerts = build_simulation_error_state(exc)
        state.run_state.set_error(message, stage=stage, alerts=alerts)
        return None
    finally:
        state.run_state.finish_run()
        state.notify(StateTopic.SIMULATION)


async def execute_motor_check_async(
    state: AppState,
) -> tuple[BallisticsResult, SafetyReport] | None:
    """Execute OpenMotor ballistics and 5-criteria safety check via nicegui.run.cpu_bound."""
    token = state.run_state.begin_run(
        status_message="Executando balística interna do motor..."
    )
    state.notify(StateTopic.SIMULATION)

    rocket = state.ensure_working_rocket()
    motor_id = rocket.motor.name or state.selected_motor_id or DEFAULT_MOTOR_ID
    check_signature = state.run_state.motor_check_signature(
        motor_id, state.catalog_state, state.editor_state
    )
    try:
        ballistics, safety = await run.cpu_bound(
            run_ballistics_check,
            motor_id,
            state.motor_overrides,
            limits_id=state.selected_limits_id,
            casing=rocket.motor.casing,
            repo_root=state.repo_root,
        )
        committed = state.run_state.commit_motor_check_result(
            ballistics,
            safety,
            expected_signature=check_signature,
            current_signature=state.run_state.motor_check_signature(
                motor_id, state.catalog_state, state.editor_state
            ),
            token=token,
        )
        if not committed:
            ui.notify(
                "A configuração mudou durante o motor check: o resultado foi descartado.",
                type="warning",
            )
            return None
        return ballistics, safety
    except Exception as exc:
        stage, message, alerts = build_simulation_error_state(exc)
        state.run_state.set_error(message, stage=stage, alerts=alerts)
        return None
    finally:
        state.run_state.finish_run()
        state.notify(StateTopic.SIMULATION)


def _attach_client_cleanup(unsubscribe: Callable[[], None]) -> None:
    try:
        context.client.on_delete(unsubscribe)
    except RuntimeError:
        return


def render_simulation_page(state: AppState) -> ui.column:
    """Render the main 6-DOF simulation configuration, execution, and telemetry page."""
    if state.catalog is None:
        state.initialize()

    catalog = state.catalog
    rocket_options = list(catalog.rocket_presets) if catalog else [state.selected_rocket_id]

    site_options = list(catalog.environment_presets) if catalog else [state.selected_site_id]
    limits_options = list(list_limits(repo_root=state.repo_root)) or [state.selected_limits_id]
    mission_options: dict[str, str] = {"": "Seleção Manual"}
    if catalog is not None:
        for mission_id in catalog.mission_presets:
            mission_options[mission_id] = mission_id
    launch_inputs: dict[str, ui.number] = {}
    syncing_controls: list[bool] = [False]
    mutable_controls: list[ui.number | ui.select] = []
    motor_select_controls: list[ui.select] = []

    root = ui.column().classes("w-full gap-4")

    @ui.refreshable
    def render_output_toggles() -> None:
        with ui.grid(columns=4).classes("w-full gap-2 grid-cols-2 sm:grid-cols-3 lg:grid-cols-4"):
            for field_name, label_pt in _OUTPUT_FIELD_LABELS:
                current_val = bool(getattr(state.output_selection, field_name))

                def _on_toggle(checked: bool, key: str = field_name) -> None:
                    state.output_selection = state.output_selection.model_copy(
                        update={key: checked}
                    )

                ui.checkbox(
                    label_pt,
                    value=current_val,
                    on_change=lambda e, fn=_on_toggle: fn(bool(e.value)),
                ).classes("text-xs")

    @ui.refreshable
    def render_results_section() -> None:
        if state.last_error or state.last_alerts:
            render_alerts_banner(
                state.last_error,
                error_stage=state.last_error_stage,
                alerts=state.last_alerts,
            )

        if state.safety_preview is not None and not state.safety_preview.all_passed:
            with ui.card().classes(f"w-full p-3 border-l-4 shadow-none {CLS_BANNER_WARN}"):
                with ui.row().classes("items-center gap-2"):
                    ui.icon("warning_amber")
                    ui.label(
                        "Aviso Não-Bloqueante de Segurança: um ou mais critérios do motor "
                        "falharam (fail-closed). A simulação 6-DOF não foi bloqueada."
                    ).classes("text-sm font-medium")

        flight_safety_report = (
            state.last_flight_safety
            if state.last_flight_safety is not None
            else (
                evaluate_simulation_flight_safety(state.current_result)
                if state.current_result is not None
                else None
            )
        )

        # Compact safety status bar always visible above KPIs and result tabs.
        motor_status_label = (
            "Motor: PASS"
            if state.safety_preview is not None and state.safety_preview.all_passed
            else "Motor: FAIL"
            if state.safety_preview is not None
            else "Motor: Aguardando"
        )
        motor_status_color = (
            "positive"
            if state.safety_preview is not None and state.safety_preview.all_passed
            else "negative"
            if state.safety_preview is not None
            else "grey"
        )
        if flight_safety_report is None:
            flight_status_label, flight_status_color = "Voo: N/A", "grey"
        elif flight_safety_report.overall_status == FlightSafetyStatus.PASS:
            flight_status_label, flight_status_color = "Voo: PASS", "positive"
        elif flight_safety_report.overall_status == FlightSafetyStatus.WARN:
            flight_status_label, flight_status_color = "Voo: WARN", "warning"
        elif flight_safety_report.overall_status == FlightSafetyStatus.FAIL:
            flight_status_label, flight_status_color = "Voo: FAIL", "negative"
        else:
            flight_status_label, flight_status_color = "Voo: N/A", "grey"

        with ui.row().classes(
            "w-full items-center justify-between flex-wrap gap-2 px-3 py-2 rounded "
            f"{CLS_CARD_MUTED}"
        ):
            ui.label("Status de Segurança").classes(
                f"text-xs font-semibold uppercase {CLS_TEXT_MUTED}"
            )
            with ui.row().classes("items-center gap-2 flex-wrap"):
                ui.badge(motor_status_label, color=motor_status_color)
                ui.badge(flight_status_label, color=flight_status_color)

        def _on_flight_metrics_change(keys: tuple[str, ...]) -> None:
            state.selected_flight_metrics = keys
            render_results_section.refresh()

        def _on_ballistics_metrics_change(keys: tuple[str, ...]) -> None:
            state.selected_ballistics_metrics = keys
            render_results_section.refresh()

        active_motor = None
        if state.current_result is not None:
            executed_config = state.current_result.executed_config
            if executed_config is not None:
                active_motor = executed_config.mission.rocket.motor
        elif state.working_rocket_spec is not None:
            active_motor = state.working_rocket_spec.motor

        if state.current_result is not None:
            render_simulation_metrics_summary(
                state.current_result,
                motor=active_motor,
                selected_flight_keys=state.selected_flight_metrics,
                selected_ballistics_keys=state.selected_ballistics_metrics,
                on_flight_keys_change=_on_flight_metrics_change,
                on_ballistics_keys_change=_on_ballistics_metrics_change,
            )
        elif state.ballistics_preview is not None:
            with ui.card().classes(f"w-full p-4 shadow-sm {CLS_CARD}"):
                with ui.row().classes("w-full items-center justify-between flex-wrap gap-2 mb-2"):
                    ui.label("Prévia de Balística Interna (.ric)").classes(
                        f"text-sm font-semibold {CLS_TEXT}"
                    )
                    render_metric_selector(
                        label="Escolher métricas do Motor",
                        catalog=BALLISTICS_METRIC_CATALOG,
                        selected_keys=state.selected_ballistics_metrics,
                        on_change=_on_ballistics_metrics_change,
                    )
                render_ballistics_metrics_cards(
                    state.ballistics_preview,
                    motor=active_motor,
                    selected_keys=state.selected_ballistics_metrics,
                )
        else:
            render_flight_metrics_cards(None)

        with ui.card().classes(f"w-full p-3 shadow-sm {CLS_CARD}"):
            with ui.tabs().classes("w-full") as result_tabs:
                tab_telemetry = ui.tab("Gráficos & Telemetria", icon="show_chart")
                tab_safety = ui.tab("Segurança Motor & Voo", icon="verified_user")
                tab_audit = ui.tab("Auditoria de Execução", icon="fact_check")

            with ui.tab_panels(result_tabs, value=tab_telemetry).classes(
                "w-full bg-transparent"
            ):
                with ui.tab_panel(tab_telemetry).classes("w-full p-0 pt-2"):
                    render_telemetry_tabs(
                        state.current_result, ballistics=state.ballistics_preview
                    )
                with ui.tab_panel(tab_safety).classes("w-full p-0 pt-2"):
                    with ui.column().classes("w-full gap-3"):
                        render_safety_panel(state.safety_preview)
                        render_flight_safety_panel(flight_safety_report)
                with ui.tab_panel(tab_audit).classes("w-full p-0 pt-2"):
                    render_execution_audit_panel(state.current_audit_report)

    @ui.refreshable
    def render_motor_picker() -> None:
        def _on_motor_change(value: object) -> None:
            try:
                state.load_motor_into_session(str(value) if value else "")
            except (FileNotFoundError, SimulationServiceError, ValueError) as exc:
                ui.notify(f"Falha ao carregar motor: {exc}", type="negative")

        with ui.column().classes("w-full gap-1"):
            motor_select = ui.select(
                options=state.selectable_motor_options(),
                value=state.selected_motor_id or "",
                label="Motor",
                on_change=lambda e: _on_motor_change(e.value),
            ).classes("w-full")
            mutable_controls.append(motor_select)
            for stale in motor_select_controls:
                if stale in mutable_controls:
                    mutable_controls.remove(stale)
            motor_select_controls[:] = [motor_select]
            ui.button(
                "Importar motor (.ric)",
                icon="upload_file",
                on_click=motor_import_dialog.open,
            ).props("flat dense color=primary no-caps")

    with root:
        async def _on_motor_imported() -> None:
            render_motor_picker.refresh()
            await execute_motor_check_async(state)

        motor_import_dialog = render_motor_import_dialog(state, on_imported=_on_motor_imported)

        @ui.refreshable
        def render_custom_rocket_banner() -> None:
            if state.working_rocket_spec is not None:
                with ui.card().classes(f"w-full p-3 border-l-4 shadow-none {CLS_BANNER_INFO}"):
                    with ui.row().classes("w-full items-center justify-between flex-wrap gap-2"):
                        with ui.row().classes("items-center gap-2"):
                            ui.icon("tune")
                            label_text = (
                                f"Foguete customizado ativo na sessão: "
                                f"{state.working_rocket_spec.name}"
                                + (
                                    " (alterações não salvas)"
                                    if state.has_unsaved_rocket_changes
                                    else ""
                                )
                            )
                            ui.label(label_text).classes("text-sm font-medium")
                        with ui.row().classes("items-center gap-2"):
                            ui.button(
                                "Abrir Configuração",
                                icon="settings",
                                on_click=lambda: ui.navigate.to("/config"),
                            ).props("flat dense color=primary")
                            ui.button(
                                "Restaurar Preset",
                                icon="restart_alt",
                                on_click=lambda: (
                                    state.reset_working_rocket(),
                                    ui.notify("Foguete restaurado para o preset.", type="info"),
                                ),
                            ).props("flat dense color=grey")

        split_grid = ui.element("div").classes(
            "w-full grid grid-cols-1 lg:grid-cols-12 gap-4 items-start"
        )
        with split_grid:
            left_col = ui.column().classes("w-full lg:col-span-4 lg:sticky lg:top-4 gap-3")
            right_col = ui.column().classes("w-full lg:col-span-8 gap-3")

        with left_col:
            render_custom_rocket_banner()

        with left_col, ui.card().classes(f"w-full p-4 shadow-sm {CLS_CARD}"):
            with ui.row().classes("w-full items-center justify-between flex-wrap gap-2 mb-2"):
                ui.label("Configuração da Missão e Física 6-DOF").classes(
                    f"text-base font-semibold {CLS_TEXT}"
                )
                status_label = ui.label(state.status_message).classes(
                    f"text-xs font-medium {CLS_TEXT_MUTED}"
                )

            with ui.grid(columns=2).classes("w-full gap-2.5 grid-cols-1 sm:grid-cols-2"):
                mission_select = ui.select(
                    options=mission_options,
                    value=state.selected_mission_id or "",
                    label="Missão (Preset)",
                ).classes("w-full")
                rocket_select = ui.select(
                    options=rocket_options,
                    value=state.selected_rocket_id,
                    label="Foguete",
                ).classes("w-full")
                render_motor_picker()
                site_select = ui.select(
                    options=site_options,
                    value=state.selected_site_id,
                    label="Sítio / Atmosfera (.nc)",
                ).classes("w-full")
                limits_select = ui.select(
                    options=limits_options,
                    value=state.selected_limits_id,
                    label="Limites de Segurança",
                ).classes("w-full sm:col-span-2")
                mutable_controls.extend(
                    (mission_select, rocket_select, site_select, limits_select)
                )

            with ui.column().classes("w-full gap-1 mt-1"):
                mission_rocket_switch = ui.switch(
                    "Ao selecionar missão, carregar também o foguete dela",
                    value=False,
                ).classes("text-xs")
                mission_atmosphere_label = ui.label(state.atmosphere_summary()).classes(
                    f"text-xs font-medium {CLS_TEXT_MUTED}"
                )

            def _refresh_mission_label() -> None:
                mission_atmosphere_label.set_text(state.atmosphere_summary())

            def _sync_launch_controls() -> None:
                for key, value in (
                    ("inclination", state.launch_config.inclination_deg),
                    ("heading", state.launch_config.heading_deg),
                    ("rail_length", state.launch_config.rail_length_m),
                    ("max_time", state.launch_config.max_time_s),
                ):
                    control = launch_inputs.get(key)
                    if control is not None:
                        control.value = value

            def _on_mission_change(value: object) -> None:
                if syncing_controls[0]:
                    return
                mission_id = str(value) if value else ""
                try:
                    syncing_controls[0] = True
                    if mission_id:
                        state.apply_mission_preset(
                            mission_id,
                            load_mission_rocket=bool(mission_rocket_switch.value),
                        )
                        site_select.value = state.selected_site_id
                        if mission_rocket_switch.value:
                            rocket_select.value = state.selected_rocket_id
                            render_motor_picker.refresh()
                        ui.notify(state.status_message, type="info")
                    else:
                        state.clear_mission_selection()
                    _sync_launch_controls()
                    _refresh_mission_label()
                    render_results_section.refresh()
                except (FileNotFoundError, SimulationServiceError, ValueError) as exc:
                    ui.notify(f"Falha ao aplicar missão: {exc}", type="negative")
                finally:
                    syncing_controls[0] = False

            def _on_rocket_change(value: object) -> None:
                if syncing_controls[0]:
                    return
                rocket_id = str(value) if value else ""
                if not rocket_id or rocket_id == state.selected_rocket_id:
                    return
                previous_id = state.selected_rocket_id
                try:
                    state.load_rocket_into_config(rocket_id)
                    render_motor_picker.refresh()
                    _refresh_mission_label()
                    render_results_section.refresh()
                    ui.notify(
                        f"Foguete '{rocket_id}' carregado para a simulação.", type="info"
                    )
                except (FileNotFoundError, SimulationServiceError, ValueError) as exc:
                    state.selected_rocket_id = previous_id
                    ui.notify(f"Falha ao carregar foguete: {exc}", type="negative")

            def _on_site_change(value: object) -> None:
                if syncing_controls[0]:
                    return
                state.selected_site_id = str(value)
                if state.selected_mission_id is not None:
                    state.clear_mission_selection()
                    syncing_controls[0] = True
                    try:
                        mission_select.value = ""
                    finally:
                        syncing_controls[0] = False
                    ui.notify(
                        "Missão removida: sítio manual selecionado.", type="info"
                    )
                else:
                    state.invalidate_simulation_results(clear_ballistics=True)
                _refresh_mission_label()
                render_results_section.refresh()

            def _on_limits_change(value: object) -> None:
                if syncing_controls[0]:
                    return
                state.selected_limits_id = str(value)
                state.invalidate_simulation_results(clear_ballistics=True)
                render_results_section.refresh()

            mission_select.on_value_change(lambda e: _on_mission_change(e.value))
            rocket_select.on_value_change(lambda e: _on_rocket_change(e.value))
            site_select.on_value_change(lambda e: _on_site_change(e.value))
            limits_select.on_value_change(lambda e: _on_limits_change(e.value))

            ui.separator().classes("my-3")

            with ui.grid(columns=2).classes("w-full gap-2.5 grid-cols-1 sm:grid-cols-2"):
                launch_inputs["inclination"] = ui.number(
                    label="Inclinação da Rampa (°)",
                    value=state.launch_config.inclination_deg,
                    min=1.0,
                    max=90.0,
                    step=0.5,
                ).classes("w-full")
                launch_inputs["inclination"].on_value_change(
                    lambda e: None
                    if syncing_controls[0]
                    else _update_launch(
                        state,
                        inclination_deg=e.value,
                        control=launch_inputs["inclination"],
                    )
                )
                launch_inputs["heading"] = ui.number(
                    label="Azimute / Heading (°)",
                    value=state.launch_config.heading_deg,
                    min=0.0,
                    max=360.0,
                    step=5.0,
                ).classes("w-full")
                launch_inputs["heading"].on_value_change(
                    lambda e: None
                    if syncing_controls[0]
                    else _update_launch(
                        state, heading_deg=e.value, control=launch_inputs["heading"]
                    )
                )
                launch_inputs["rail_length"] = ui.number(
                    label="Comprimento do Trilho (m)",
                    value=state.launch_config.rail_length_m,
                    min=0.5,
                    step=0.5,
                ).classes("w-full")
                launch_inputs["rail_length"].on_value_change(
                    lambda e: None
                    if syncing_controls[0]
                    else _update_launch(
                        state, rail_length_m=e.value, control=launch_inputs["rail_length"]
                    )
                )
                launch_inputs["max_time"] = ui.number(
                    label="Tempo Máx. Simulação (s)",
                    value=state.launch_config.max_time_s,
                    min=1.0,
                    step=30.0,
                ).classes("w-full")
                launch_inputs["max_time"].on_value_change(
                    lambda e: None
                    if syncing_controls[0]
                    else _update_launch(
                        state, max_time_s=e.value, control=launch_inputs["max_time"]
                    )
                )
                mutable_controls.extend(launch_inputs.values())

            def _set_dry_mass_override(raw_value: float | int | None) -> None:
                if syncing_controls[0]:
                    return
                state.dry_mass_override_kg = (
                    float(raw_value) if raw_value is not None else None
                )
                state.invalidate_simulation_results(clear_ballistics=True)

            with ui.grid(columns=2).classes(
                "w-full gap-2.5 grid-cols-1 sm:grid-cols-2 mt-2 items-center"
            ):
                mass_override_input = ui.number(
                    label="Massa Seca Medida (kg)",
                    value=state.dry_mass_override_kg,
                    min=0.1,
                    step=0.1,
                    on_change=lambda e: _set_dry_mass_override(e.value),
                ).classes("w-full")
                mass_override_input.set_visibility(state.mass_mode == "measured")
                mutable_controls.append(mass_override_input)

                def _on_mass_mode_change(val: object) -> None:
                    if syncing_controls[0]:
                        return
                    mode: MassMode = "measured" if val == "measured" else "calculated"
                    state.mass_mode = mode
                    mass_override_input.set_visibility(mode == "measured")
                    state.invalidate_simulation_results(clear_ballistics=True)
                    state.notify(StateTopic.EDITOR, StateTopic.SIMULATION)

                mass_mode_select = ui.select(
                    options=_MASS_MODE_OPTIONS,
                    value=state.mass_mode,
                    label="Modo de Massa (MassMode)",
                    on_change=lambda e: _on_mass_mode_change(e.value),
                ).classes("w-full")

                def _on_fin_mode_change(val: object) -> None:
                    if syncing_controls[0]:
                        return
                    mode: FinGeometryMode = "trapezoidal" if val == "trapezoidal" else "freeform"
                    state.fin_geometry_mode = mode
                    state.invalidate_simulation_results(clear_ballistics=True)
                    state.notify(StateTopic.EDITOR, StateTopic.SIMULATION)

                fin_mode_select = ui.select(
                    options=_FIN_MODE_OPTIONS,
                    value=state.fin_geometry_mode,
                    label="Geometria das Aletas (FinGeometryMode)",
                    on_change=lambda e: _on_fin_mode_change(e.value),
                ).classes("w-full")
                drag_factor_input = ui.number(
                    label="Fator de Arrasto (drag_factor)",
                    value=state.drag_factor,
                    min=0.05,
                    step=0.05,
                ).classes("w-full")
                drag_factor_input.on_value_change(
                    lambda e: None
                    if syncing_controls[0]
                    else _set_positive_factor(
                        state, "drag_factor", e.value, control=drag_factor_input
                    )
                )
                thrust_factor_input = ui.number(
                    label="Fator de Empuxo (thrust_factor)",
                    value=state.thrust_factor,
                    min=0.05,
                    step=0.05,
                ).classes("w-full")
                thrust_factor_input.on_value_change(
                    lambda e: None
                    if syncing_controls[0]
                    else _set_positive_factor(
                        state, "thrust_factor", e.value, control=thrust_factor_input
                    )
                )
                mutable_controls.extend(
                    (
                        mass_mode_select,
                        fin_mode_select,
                        drag_factor_input,
                        thrust_factor_input,
                    )
                )

            with ui.row().classes("w-full items-center gap-6 mt-2 flex-wrap"):
                ode_solver_select = ui.select(
                    options=list(_ODE_SOLVER_OPTIONS),
                    value=state.launch_config.ode_solver,
                    label="Integrador ODE",
                    on_change=lambda e: None
                    if syncing_controls[0]
                    else _update_launch(state, ode_solver=str(e.value)),
                ).classes("w-40")
                terminate_apogee_switch = ui.switch(
                    "Encerrar no Apogeu (terminate_on_apogee)",
                    value=state.launch_config.terminate_on_apogee,
                    on_change=lambda e: None
                    if syncing_controls[0]
                    else _update_launch(
                        state, terminate_on_apogee=bool(e.value)
                    ),
                )

            with ui.expansion("Overrides de Motor (.ric) — MotorOverride", icon="tune").classes(
                f"w-full mt-2 {CLS_EXPANSION}"
            ):
                with ui.column().classes("w-full gap-2 p-2"):
                    render_motor_overrides_editor(state)

            with ui.expansion(
                "Air Brakes — Hardware e Controle",
                icon="compress",
            ).classes(f"w-full mt-2 {CLS_EXPANSION}"):
                with ui.column().classes("w-full gap-2 p-2"):
                    render_air_brakes_panel(state)

            with ui.expansion("Seleção de Curvas (OutputSelection)", icon="checklist").classes(
                f"w-full mt-2 {CLS_EXPANSION}"
            ):
                with ui.column().classes("w-full gap-2 p-2"):
                    with ui.row().classes("gap-2"):
                        def _select_all_outputs() -> None:
                            state.output_selection = OutputSelection.all()
                            render_output_toggles.refresh()

                        def _clear_outputs() -> None:
                            state.output_selection = OutputSelection.none()
                            render_output_toggles.refresh()

                        ui.button("Marcar Todas", on_click=_select_all_outputs).props(
                            "flat dense color=primary"
                        )
                        ui.button("Nenhuma (apenas escalares)", on_click=_clear_outputs).props(
                            "flat dense color=grey"
                        )
                    render_output_toggles()

            with ui.row().classes("w-full items-center gap-2 mt-4 flex-wrap"):
                run_sim_btn = ui.button(
                    "Executar Simulação 6-DOF",
                    icon="play_arrow",
                ).props("color=primary").classes("flex-1")
                check_motor_btn = ui.button(
                    "Verificar Motor (.ric)",
                    icon="local_fire_department",
                ).props("outline color=secondary")
                save_snapshot_btn = ui.button(
                    "Salvar Snapshot (data/runs/)",
                    icon="save",
                ).props("outline color=positive")
                ui.switch(
                    "Salvar execução automaticamente no histórico (data/runs/)",
                    value=state.auto_save_runs,
                    on_change=lambda e: setattr(state, "auto_save_runs", bool(e.value)),
                )
                spinner = ui.spinner(size="sm").classes("text-primary")
                spinner.set_visibility(state.is_running)

        with right_col:
            render_results_section()

    def _sync_buttons() -> None:
        status_label.text = state.status_message
        spinner.set_visibility(state.is_running)
        if state.is_running:
            run_sim_btn.disable()
            check_motor_btn.disable()
        else:
            run_sim_btn.enable()
            check_motor_btn.enable()
        for control in mutable_controls:
            if state.is_running:
                control.disable()
            else:
                control.enable()
        if state.current_result is not None and not state.is_running:
            save_snapshot_btn.enable()
        else:
            save_snapshot_btn.disable()

    def _sync_scalar_controls() -> None:
        if syncing_controls[0]:
            return
        syncing_controls[0] = True
        try:
            _sync_launch_controls()
            if drag_factor_input.value != state.drag_factor:
                drag_factor_input.value = state.drag_factor
            if thrust_factor_input.value != state.thrust_factor:
                thrust_factor_input.value = state.thrust_factor
            if mass_mode_select.value != state.mass_mode:
                mass_mode_select.value = state.mass_mode
            mass_override_input.set_visibility(state.mass_mode == "measured")
            if mass_override_input.value != state.dry_mass_override_kg:
                mass_override_input.value = state.dry_mass_override_kg
            if fin_mode_select.value != state.fin_geometry_mode:
                fin_mode_select.value = state.fin_geometry_mode
            if ode_solver_select.value != state.launch_config.ode_solver:
                ode_solver_select.value = state.launch_config.ode_solver
            if terminate_apogee_switch.value != state.launch_config.terminate_on_apogee:
                terminate_apogee_switch.value = state.launch_config.terminate_on_apogee
        finally:
            syncing_controls[0] = False

    def _sync_controls() -> None:
        _sync_buttons()
        _sync_scalar_controls()
        _refresh_mission_label()
        render_custom_rocket_banner.refresh()
        render_results_section.refresh()

    async def _on_run_simulation() -> None:
        await execute_simulation_async(state)
        if state.last_error:
            ui.notify(state.last_error, type="negative")
        elif state.current_result is not None:
            ui.notify(
                f"Simulação concluída: apogeu {state.current_result.flight.apogee_agl_m:.1f} m AGL",
                type="positive",
            )

    async def _on_check_motor() -> None:
        await execute_motor_check_async(state)
        if state.last_error:
            ui.notify(state.last_error, type="negative")
        elif state.ballistics_preview is not None:
            ui.notify(
                f"Balística concluída: empuxo máx. {state.ballistics_preview.max_thrust_n:.1f} N",
                type="positive",
            )

    def _on_save_snapshot() -> None:
        summary = state.save_current_run()
        if summary is not None:
            ui.notify(f"Snapshot salvo em data/runs/: {summary.run_id}", type="positive")
        elif state.last_error:
            ui.notify(state.last_error, type="negative")

    run_sim_btn.on_click(_on_run_simulation)
    check_motor_btn.on_click(_on_check_motor)
    save_snapshot_btn.on_click(_on_save_snapshot)
    _sync_buttons()

    unsub = state.subscribe(
        _sync_controls,
        topics={StateTopic.SIMULATION, StateTopic.CATALOG, StateTopic.EDITOR},
        is_alive=lambda: not root.is_deleted,
    )
    _attach_client_cleanup(unsub)
    return root


_LAUNCH_LABELS: dict[str, str] = {
    "inclination_deg": "Inclinação da rampa (°)",
    "heading_deg": "Azimute (°)",
    "rail_length_m": "Comprimento do trilho (m)",
    "max_time_s": "Tempo máximo de simulação (s)",
}


class _UnsetField:
    """Sentinel distinguishing an omitted launch field from an explicit None."""


_UNSET_FIELD = _UnsetField()


def _require_numeric(raw_value: float | int | str | None, label: str) -> float:
    """Reject None, NaN, infinity, and unparseable widget values before touching state."""
    if raw_value is None or isinstance(raw_value, bool):
        raise ValueError(f"{label} deve ser numérico, recebido {raw_value!r}")
    try:
        numeric = float(raw_value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} deve ser numérico, recebido {raw_value!r}") from exc
    if not math.isfinite(numeric):
        raise ValueError(f"{label} deve ser finito, recebido {raw_value!r}")
    return numeric


def _validate_launch_value(field_name: str, raw_value: float | int | str | None) -> float:
    """Return a validated launch parameter or raise ValueError with a user-facing message."""
    label = _LAUNCH_LABELS[field_name]
    numeric = _require_numeric(raw_value, label)
    if field_name == "inclination_deg":
        if not (0.0 < numeric <= 90.0):
            raise ValueError(f"{label} deve estar em (0, 90], recebido {numeric:g}")
    elif field_name == "heading_deg":
        if not (0.0 <= numeric <= 360.0):
            raise ValueError(f"{label} deve estar em [0, 360], recebido {numeric:g}")
        # 360 deg is the same heading as 0 deg; normalize before LaunchConfig validation.
        if numeric == 360.0:
            return 0.0
    elif numeric <= 0.0:
        raise ValueError(f"{label} deve ser > 0, recebido {numeric:g}")
    return numeric


def _update_launch(
    state: AppState,
    *,
    inclination_deg: float | int | None | _UnsetField = _UNSET_FIELD,
    heading_deg: float | int | None | _UnsetField = _UNSET_FIELD,
    rail_length_m: float | int | None | _UnsetField = _UNSET_FIELD,
    max_time_s: float | int | None | _UnsetField = _UNSET_FIELD,
    terminate_on_apogee: bool | None = None,
    ode_solver: str | None = None,
    control: ui.number | None = None,
) -> None:
    updates: dict[str, float | bool | str] = {}
    rollback_field = ""
    try:
        if not isinstance(inclination_deg, _UnsetField):
            rollback_field = "inclination_deg"
            updates[rollback_field] = _validate_launch_value(rollback_field, inclination_deg)
        if not isinstance(heading_deg, _UnsetField):
            rollback_field = "heading_deg"
            updates[rollback_field] = _validate_launch_value(rollback_field, heading_deg)
        if not isinstance(rail_length_m, _UnsetField):
            rollback_field = "rail_length_m"
            updates[rollback_field] = _validate_launch_value(rollback_field, rail_length_m)
        if not isinstance(max_time_s, _UnsetField):
            rollback_field = "max_time_s"
            updates[rollback_field] = _validate_launch_value(rollback_field, max_time_s)
    except ValueError as exc:
        ui.notify(str(exc), type="negative")
        if control is not None and rollback_field:
            control.value = getattr(state.launch_config, rollback_field)
        return
    if terminate_on_apogee is not None:
        updates["terminate_on_apogee"] = terminate_on_apogee
    if ode_solver is not None and ode_solver in _ODE_SOLVER_OPTIONS:
        updates["ode_solver"] = ode_solver
    if not updates:
        return
    previous_config = state.launch_config
    try:
        candidate = previous_config.model_copy(update=updates)
        state.launch_config = type(previous_config).model_validate(candidate.model_dump())
    except ValidationError:
        state.launch_config = previous_config
        if control is not None and rollback_field:
            control.value = getattr(previous_config, rollback_field)
        return
    state.invalidate_simulation_results(clear_ballistics=True)
    state.notify(StateTopic.EDITOR, StateTopic.SIMULATION)


def _set_positive_factor(
    state: AppState,
    attr_name: Literal["drag_factor", "thrust_factor"],
    raw_value: float | int | None,
    *,
    control: ui.number | None = None,
) -> None:
    label = "Fator de arrasto" if attr_name == "drag_factor" else "Fator de empuxo"
    try:
        numeric = _require_numeric(raw_value, label)
        if numeric <= 0.0:
            raise ValueError(f"{label} deve ser > 0, recebido {numeric:g}")
    except ValueError as exc:
        ui.notify(str(exc), type="negative")
        if control is not None:
            control.value = getattr(state, attr_name)
        return
    if numeric == getattr(state, attr_name):
        return
    setattr(state, attr_name, numeric)
    state.invalidate_simulation_results(clear_ballistics=True)
    state.notify(StateTopic.EDITOR, StateTopic.SIMULATION)


__all__ = [
    "build_simulation_error_state",
    "execute_motor_check_async",
    "execute_simulation_async",
    "parse_override_value",
    "render_simulation_page",
]
