"""Run & Debug calculation inspector drawer: Call Stack, Watch, Step Inspector, Time Scrubber."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Final

from nicegui import context, ui
from nicegui.events import GenericEventArguments

from frontend.components.rocket_blueprint import build_rocket_blueprint_svg
from frontend.state.topics import StateTopic
from hefesto.domain import (
    CalculationTrace,
    FlightResult,
    RocketSpec,
    TraceStage,
    TraceStatus,
    TraceStep,
    WatchpointAlert,
)
from hefesto.services import (
    build_static_calculation_trace,
    build_working_rocket_blueprint,
    flight_time_bounds,
    sample_flight_state_at_time,
)

if TYPE_CHECKING:
    from frontend.state import AppState

_STATUS_BADGE: Final[dict[TraceStatus, tuple[str, str]]] = {
    "ok": ("OK", "bg-emerald-900/70 text-emerald-300 border border-emerald-700"),
    "warn": ("WARN", "bg-amber-900/70 text-amber-300 border border-amber-700"),
    "fail": ("FAIL", "bg-rose-900/70 text-rose-300 border border-rose-700"),
    "skipped": ("SKIP", "bg-slate-800 text-slate-400 border border-slate-700"),
}


def _attach_client_cleanup(unsubscribe: Callable[[], None]) -> None:
    try:
        context.client.on_delete(unsubscribe)
    except RuntimeError:
        return


def _format_scalar_value(value: float | str | None, unit: str) -> str:
    if value is None:
        return "—"
    if isinstance(value, float):
        mag = abs(value)
        if mag == 0.0:
            formatted = "0"
        elif mag >= 1000.0 or mag < 1e-3:
            formatted = f"{value:.4g}"
        else:
            formatted = f"{value:.4f}".rstrip("0").rstrip(".")
        return f"{formatted} {unit}".strip()
    return f"{value} {unit}".strip()


def format_trace_value(step: TraceStep) -> str:
    """Format a TraceStep value with its SI unit for compact monospace display."""
    return _format_scalar_value(step.value, step.unit)


def format_watchpoint_summary(wp: WatchpointAlert) -> str:
    """Format WatchpointAlert observed and threshold values cleanly without raw float noise."""
    observed = _format_scalar_value(wp.observed_value, wp.unit)
    threshold = _format_scalar_value(wp.threshold_value, wp.unit)
    return f"{wp.condition} · obs: {observed} · lim: {threshold}"


def find_trace_step(
    trace: CalculationTrace,
    step_id: str | None,
) -> tuple[TraceStage, TraceStep] | None:
    """Locate (stage, step) by step_id across all stages in CalculationTrace."""
    if not step_id:
        return None
    for stage in trace.stages:
        for step in stage.steps:
            if step.step_id == step_id:
                return stage, step
    return None


def resolve_active_calculation_trace(state: AppState) -> CalculationTrace | None:
    """Return the active simulation trace, or a live static preview trace if a rocket is loaded."""
    result = state.run_state.last_result
    if result is not None and result.calculation_trace is not None:
        return result.calculation_trace
    rocket = state.editor_state.working_rocket_spec
    if rocket is None:
        return None
    return build_static_calculation_trace(
        rocket,
        motor=rocket.motor,
        drag_factor=state.editor_state.drag_factor,
        mass_mode=state.editor_state.mass_mode,
    )


def _has_temporal_telemetry(flight: FlightResult) -> bool:
    return bool(
        flight.altitude_agl_series
        or flight.speed_series
        or flight.vertical_velocity_series
        or flight.mach_series
        or flight.air_brake_time_s
    )


def _active_rocket_for_scrubber(state: AppState) -> RocketSpec | None:
    result = state.run_state.last_result
    if result is not None and result.executed_config is not None:
        return result.executed_config.mission.rocket
    return state.editor_state.working_rocket_spec


def _render_time_scrubber(state: AppState, flight: FlightResult) -> None:
    t_min, t_max = flight_time_bounds(flight)
    current_t = max(t_min, min(t_max, state.run_state.scrubber_time_s))
    snapshot = sample_flight_state_at_time(flight, current_t)
    rocket = _active_rocket_for_scrubber(state)

    with ui.column().classes(
        "w-full gap-2 p-3 rounded-lg bg-slate-900 border border-slate-800 mt-2"
    ):
        with ui.row().classes("w-full items-center justify-between"):
            ui.label("Time Scrubber Pós-Voo").classes(
                "text-xs font-semibold uppercase tracking-wider text-violet-300"
            )
            ui.label(f"t = {snapshot.time_s:.2f} s / {t_max:.2f} s").classes(
                "text-xs font-mono text-slate-300"
            )

        step_s = max(0.05, round((t_max - t_min) / 200.0, 3)) if t_max > t_min else 0.1

        def _on_slider_commit(e: GenericEventArguments) -> None:
            if isinstance(e.args, (int, float)) and not isinstance(e.args, bool):
                state.run_state.set_scrubber_time(float(e.args))

        # Commit on slider release ('change') with throttle so dragging never floods WebSocket
        # or destroys the slider DOM element mid-drag by refreshing the mini-SVG every pixel.
        scrubber_slider = (
            ui.slider(
                min=t_min,
                max=max(t_max, t_min + 0.1),
                step=step_s,
                value=current_t,
            )
            .props("dense color=deep-purple-5")
            .classes("w-full")
        )
        scrubber_slider.on("change", _on_slider_commit, throttle=0.1)

        burnout_t = (
            float(rocket.motor.burn_time_s[1])
            if rocket is not None
            else min(t_max, flight.apogee_time_s * 0.2)
        )
        apogee_t = max(t_min, min(t_max, float(flight.apogee_time_s)))

        with ui.row().classes("w-full items-center justify-between flex-wrap gap-1"):
            with ui.row().classes("gap-1"):
                ui.button(
                    "-0.5s",
                    on_click=lambda: state.run_state.set_scrubber_time(
                        max(t_min, current_t - 0.5)
                    ),
                ).props("dense flat size=sm color=purple-3")
                ui.button(
                    "+0.5s",
                    on_click=lambda: state.run_state.set_scrubber_time(
                        min(t_max, current_t + 0.5)
                    ),
                ).props("dense flat size=sm color=purple-3")
            with ui.row().classes("gap-1"):
                ui.button(
                    "Burnout",
                    on_click=lambda t=burnout_t: state.run_state.set_scrubber_time(t),
                ).props("dense outline size=sm color=amber-4")
                ui.button(
                    "Apogeu",
                    on_click=lambda t=apogee_t: state.run_state.set_scrubber_time(t),
                ).props("dense outline size=sm color=cyan-4")
                ui.button(
                    "Impacto",
                    on_click=lambda t=t_max: state.run_state.set_scrubber_time(t),
                ).props("dense outline size=sm color=rose-4")

        with ui.grid(columns=3).classes("w-full gap-1.5 text-xs font-mono"):
            metrics: list[tuple[str, str]] = [
                ("Altitude AGL", f"{snapshot.altitude_agl_m:.1f} m"),
                ("Vz", f"{snapshot.vertical_speed_m_s:.1f} m/s"),
                ("Velocidade", f"{snapshot.speed_m_s:.1f} m/s"),
                ("Mach", f"{snapshot.mach:.3f}" if snapshot.mach is not None else "—"),
                (
                    "Aceleração",
                    f"{snapshot.acceleration_m_s2:.1f} m/s²"
                    if snapshot.acceleration_m_s2 is not None
                    else "—",
                ),
                (
                    "Air Brake",
                    f"{snapshot.air_brake_actual * 100.0:.0f}%"
                    if snapshot.air_brake_actual is not None
                    else "—",
                ),
            ]
            for title, val in metrics:
                with ui.column().classes(
                    "p-1.5 rounded bg-slate-950 border border-slate-800 gap-0"
                ):
                    ui.label(title).classes("text-[10px] text-slate-400")
                    ui.label(val).classes("text-xs font-semibold text-slate-100")

        if snapshot.air_brake_actual is not None and snapshot.air_brake_commanded is not None:
            cd_txt = (
                f" · Cd={snapshot.air_brake_cd:.3f}" if snapshot.air_brake_cd is not None else ""
            )
            ui.label(
                f"Air Brake: cmd={snapshot.air_brake_commanded * 100.0:.0f}% · "
                f"real={snapshot.air_brake_actual * 100.0:.0f}%{cd_txt}"
            ).classes("text-[11px] font-mono text-pink-300")

        if rocket is not None:
            mini_geom = build_working_rocket_blueprint(
                rocket,
                motor=rocket.motor,
                air_brake_deployment=snapshot.air_brake_actual,
            )
            mini_svg = build_rocket_blueprint_svg(
                mini_geom,
                view_mode="external",
                selected_component_id=state.editor_state.selected_component_id,
                width_px=420,
                height_px=138,
            )
            ui.html(mini_svg, sanitize=False).classes("w-full")


def render_debug_inspector_panel(state: AppState) -> ui.column:
    """Render the Run & Debug inspector panel (Call Stack, Watch, Step Inspector, Time Scrubber)."""
    state.run_state.bind_topic_notifier(state.notify)
    state.editor_state.bind_topic_notifier(state.notify)

    root = ui.column().classes("w-full gap-3 text-slate-100")

    def _select_step_and_highlight(stage_id: str, step: TraceStep) -> None:
        state.run_state.select_trace_step(step.step_id, stage_id=stage_id)
        if step.component_id is not None:
            state.editor_state.select_blueprint_component(step.component_id)

    def _jump_to_watchpoint(wp: WatchpointAlert) -> None:
        state.run_state.select_trace_stage(wp.stage_id)
        if wp.time_s is not None:
            state.run_state.set_scrubber_time(wp.time_s)

    @ui.refreshable
    def render_body() -> None:
        trace = resolve_active_calculation_trace(state)
        mode_label = (
            "VAZIO"
            if trace is None
            else ("SIMULAÇÃO 6-DOF" if trace.mode == "simulation" else "PREVIEW ESTÁTICO")
        )
        mode_cls = (
            "bg-slate-800 text-slate-400"
            if trace is None
            else (
                "bg-violet-900/80 text-violet-200 border border-violet-500/60"
                if trace.mode == "simulation"
                else "bg-sky-900/70 text-sky-200 border border-sky-500/60"
            )
        )

        with ui.row().classes("w-full items-center justify-between gap-2"):
            with ui.row().classes("items-center gap-2"):
                ui.icon("bug_report").classes("text-violet-400 text-lg")
                ui.label("Run & Debug").classes("text-sm font-bold tracking-wide text-slate-100")
            ui.label(mode_label).classes(f"text-[10px] font-mono px-2 py-0.5 rounded {mode_cls}")

        with ui.row().classes("w-full items-center justify-between text-xs text-slate-400"):
            ui.checkbox(
                "Capturar Trace 6-DOF",
                value=state.run_state.capture_trace_enabled,
                on_change=lambda e: state.run_state.set_capture_trace_enabled(bool(e.value)),
            ).props("dense dark color=deep-purple-5").classes("text-xs text-slate-300")
            if trace is not None:
                ui.label(f"Total: {trace.total_duration_ms:.1f} ms").classes(
                    "font-mono text-[11px]"
                )

        if trace is None:
            ui.label(
                "Carregue um foguete ou execute uma simulação para inspecionar "
                "os cálculos passo a passo."
            ).classes("text-xs text-slate-400 p-3 rounded bg-slate-900 border border-slate-800")
            return

        # 1. Watch + Watchpoints
        with ui.column().classes(
            "w-full gap-1.5 p-2.5 rounded-lg bg-slate-900 border border-slate-800"
        ):
            ui.label("Watch & Watchpoints").classes(
                "text-[11px] font-semibold uppercase tracking-wider text-slate-400"
            )
            pinned_found = 0
            for pin_id in state.run_state.pinned_watch_ids:
                located = find_trace_step(trace, pin_id)
                if located is None:
                    continue
                st_stage, st_step = located
                pinned_found += 1
                with ui.row().classes(
                    "w-full items-center justify-between gap-1 px-2 py-1 rounded "
                    "bg-slate-950/80 border border-slate-800"
                ):
                    ui.button(
                        f"{st_step.symbol} = {format_trace_value(st_step)}",
                        on_click=lambda s_id=st_stage.stage_id, st=st_step: (
                            _select_step_and_highlight(s_id, st)
                        ),
                    ).props("flat dense no-caps size=sm color=purple-2").classes(
                        "font-mono text-xs text-left"
                    )
                    ui.button(
                        icon="close",
                        on_click=lambda pid=pin_id: state.run_state.toggle_watch_pin(pid),
                    ).props("flat dense round size=xs color=grey-5")
            if pinned_found == 0:
                ui.label("Nenhuma variável fixada disponível neste modo.").classes(
                    "text-[11px] text-slate-500"
                )

            if trace.watchpoints:
                for wp in trace.watchpoints:
                    wp_cls = (
                        "bg-rose-950/60 border-rose-700 text-rose-200"
                        if wp.severity == "fail"
                        else "bg-amber-950/60 border-amber-700 text-amber-200"
                    )
                    with ui.row().classes(
                        "w-full items-center justify-between gap-1 px-2 py-1.5 rounded border "
                        f"{wp_cls}"
                    ):
                        with ui.column().classes("gap-0 flex-1"):
                            ui.label(f"[{wp.severity.upper()}] {wp.label}").classes(
                                "text-xs font-semibold"
                            )
                            ui.label(format_watchpoint_summary(wp)).classes(
                                "text-[10px] font-mono opacity-90"
                            )
                        ui.button(
                            "Ir",
                            on_click=lambda item=wp: _jump_to_watchpoint(item),
                        ).props("flat dense size=xs color=white")

        # 2. Call Stack (Pipeline Stages)
        active_stage_id = state.run_state.selected_trace_stage_id
        active_stage = next(
            (s for s in trace.stages if s.stage_id == active_stage_id),
            None,
        )
        if active_stage is None:
            active_stage = next(
                (s for s in trace.stages if s.status != "skipped"),
                trace.stages[0] if trace.stages else None,
            )

        with ui.column().classes(
            "w-full gap-1 p-2.5 rounded-lg bg-slate-900 border border-slate-800"
        ):
            ui.label("Call Stack (Pipeline)").classes(
                "text-[11px] font-semibold uppercase tracking-wider text-slate-400 mb-0.5"
            )
            for stage in trace.stages:
                is_active = active_stage is not None and stage.stage_id == active_stage.stage_id
                badge_text, badge_cls = _STATUS_BADGE[stage.status]
                row_cls = (
                    "border-violet-500 bg-violet-950/60"
                    if is_active
                    else "border-slate-800 bg-slate-950/60 hover:border-slate-700"
                )
                stage_row = ui.row().classes(
                    "w-full items-center justify-between px-2 py-1.5 rounded border "
                    f"cursor-pointer {row_cls}"
                )
                stage_row.on(
                    "click",
                    lambda _, sid=stage.stage_id: state.run_state.select_trace_stage(sid),
                )
                with stage_row:
                    with ui.row().classes("items-center gap-2"):
                        ui.label(badge_text).classes(
                            f"text-[10px] font-mono px-1.5 py-0.5 rounded {badge_cls}"
                        )
                        ui.label(stage.title).classes("text-xs font-medium text-slate-100")
                    ui.label(f"{stage.duration_ms:.1f} ms").classes(
                        "text-[11px] font-mono text-slate-400"
                    )

        # 3. Variables & Step Inspector
        if active_stage is not None:
            with ui.column().classes(
                "w-full gap-1.5 p-2.5 rounded-lg bg-slate-900 border border-slate-800"
            ):
                ui.label(f"Variáveis · {active_stage.title}").classes(
                    "text-[11px] font-semibold uppercase tracking-wider text-slate-400"
                )
                if not active_stage.steps:
                    ui.label("Estágio sem passos registrados (ignorado neste modo).").classes(
                        "text-xs text-slate-500"
                    )
                else:
                    selected_step_id = state.run_state.selected_trace_step_id
                    selected_step = next(
                        (st for st in active_stage.steps if st.step_id == selected_step_id),
                        active_stage.steps[0],
                    )
                    for step in active_stage.steps:
                        is_sel = step.step_id == selected_step.step_id
                        is_pinned = step.step_id in state.run_state.pinned_watch_ids
                        item_cls = (
                            "border-violet-500 bg-violet-950/70"
                            if is_sel
                            else "border-slate-800 bg-slate-950/60"
                        )
                        with ui.row().classes(
                            "w-full items-center justify-between gap-1 px-2 py-1 rounded border "
                            f"{item_cls}"
                        ):
                            ui.button(
                                f"{step.symbol} · {step.label}",
                                on_click=lambda sid=active_stage.stage_id, st=step: (
                                    _select_step_and_highlight(sid, st)
                                ),
                            ).props("flat dense no-caps size=sm color=white").classes(
                                "text-xs text-left flex-1 justify-start"
                            )
                            with ui.row().classes("items-center gap-1"):
                                ui.label(format_trace_value(step)).classes(
                                    "text-[11px] font-mono text-violet-200"
                                )
                                pin_color = "deep-purple-3" if is_pinned else "grey-6"
                                ui.button(
                                    icon="push_pin",
                                    on_click=lambda sid=step.step_id: (
                                        state.run_state.toggle_watch_pin(sid)
                                    ),
                                ).props(f"flat dense round size=xs color={pin_color}")

                    # Step Inspector Card
                    with ui.column().classes(
                        "w-full gap-1 p-2.5 mt-1 rounded bg-slate-950 border border-violet-500/60"
                    ):
                        ui.label(f"Step Inspector · {selected_step.label}").classes(
                            "text-xs font-semibold text-violet-300"
                        )
                        ui.label(f"Equação: {selected_step.formula}").classes(
                            "text-xs font-mono text-slate-200"
                        )
                        ui.label(f"Substituído: {selected_step.substituted}").classes(
                            "text-xs font-mono text-emerald-300"
                        )
                        ui.label(f"Resultado: {format_trace_value(selected_step)}").classes(
                            "text-xs font-mono font-bold text-white"
                        )
                        ui.label(f"Fonte: {selected_step.source_ref}").classes(
                            "text-[10px] font-mono text-slate-400"
                        )
                        if selected_step.notes:
                            ui.label(selected_step.notes).classes("text-[11px] text-slate-300")
                        if selected_step.component_id is not None:
                            ui.button(
                                f"Destacar no Blueprint ({selected_step.component_id})",
                                icon="center_focus_strong",
                                on_click=lambda cid=selected_step.component_id: (
                                    state.editor_state.select_blueprint_component(cid)
                                ),
                            ).props("dense outline size=sm color=deep-purple-3").classes("mt-1")

        # 4. Time Scrubber (when last_result has temporal telemetry)
        if state.run_state.last_result is not None and _has_temporal_telemetry(
            state.run_state.last_result.flight
        ):
            _render_time_scrubber(state, state.run_state.last_result.flight)

    with root:
        render_body()

    def _refresh() -> None:
        render_body.refresh()

    unsub = state.subscribe(
        _refresh,
        topics={StateTopic.SIMULATION, StateTopic.EDITOR, StateTopic.CATALOG},
        is_alive=lambda: not root.is_deleted,
    )
    _attach_client_cleanup(unsub)
    return root


def render_debug_drawer(state: AppState) -> ui.right_drawer:
    """Create the retractable Run & Debug right_drawer mounted in the app shell."""
    drawer = (
        ui.right_drawer(value=state.run_state.debug_drawer_open, bordered=True)
        .props("width=460 overlay")
        .classes("bg-slate-950 text-slate-100 p-3")
    )
    with drawer:
        render_debug_inspector_panel(state)
    return drawer


__all__ = [
    "find_trace_step",
    "format_trace_value",
    "format_watchpoint_summary",
    "render_debug_drawer",
    "render_debug_inspector_panel",
    "resolve_active_calculation_trace",
]
