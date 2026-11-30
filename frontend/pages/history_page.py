"""On-demand run snapshot history page (data/runs/)."""

from __future__ import annotations

from collections.abc import Callable

from nicegui import context, ui

from frontend.components import (
    render_alerts_banner,
    render_execution_audit_panel,
    render_run_comparison_panel,
    render_safety_panel,
    render_simulation_metrics_summary,
)
from frontend.state import AppState, StateTopic
from frontend.theme import (
    CLS_BANNER_FAIL,
    CLS_CARD,
    CLS_CARD_MUTED,
    CLS_EXPANSION,
    CLS_TEXT,
    CLS_TEXT_MUTED,
)
from hefesto.domain import RunSummary
from hefesto.services import load_run_snapshot


def _attach_client_cleanup(unsubscribe: Callable[[], None]) -> None:
    try:
        context.client.on_delete(unsubscribe)
    except RuntimeError:
        return


def _safety_badge(summary: RunSummary) -> tuple[str, str]:
    if summary.safety_passed is True:
        return ("Segurança OK", "positive")
    if summary.safety_passed is False:
        return ("Falha Não-Bloqueante", "warning")
    return ("Sem Balística", "grey")


def render_history_page(state: AppState) -> ui.column:
    """Render manual on-demand SimulationResult snapshot save, list, load, and delete."""
    state.refresh_runs()

    root = ui.column().classes("w-full gap-4")

    @ui.refreshable
    def render_current_action_card() -> None:
        with ui.card().classes(f"w-full p-4 shadow-sm {CLS_CARD}"):
            with ui.row().classes("w-full items-center justify-between flex-wrap gap-3"):
                with ui.column().classes("gap-1"):
                    ui.label("Snapshots Sob Demanda (data/runs/)").classes(
                        f"text-lg font-semibold {CLS_TEXT}"
                    )
                    if state.current_result is None:
                        ui.label(
                            "Nenhuma simulação ativa em memória para salvar."
                        ).classes(f"text-xs {CLS_TEXT_MUTED}")
                    else:
                        res = state.current_result
                        ui.label(
                            f"Execução ativa: {res.run_id} · {res.mission_name} "
                            f"({res.flight.apogee_agl_m:.1f} m AGL)"
                        ).classes(f"text-xs {CLS_TEXT}")

                with ui.row().classes("items-center gap-2"):
                    save_btn = ui.button(
                        "Salvar Snapshot Atual",
                        icon="save",
                        on_click=_on_save_current,
                    ).props("color=primary")
                    if state.current_result is None:
                        save_btn.disable()
                    ui.button(
                        "Atualizar Lista",
                        icon="refresh",
                        on_click=lambda: (state.refresh_runs(), render_snapshots_list.refresh()),
                    ).props("outline color=primary")

    @ui.refreshable
    def render_snapshots_list() -> None:
        if state.last_error:
            render_alerts_banner(
                state.last_error,
                error_stage=state.last_error_stage,
                alerts=state.last_alerts,
            )

        summaries = state.run_summaries
        if not summaries:
            with ui.card().classes(f"w-full p-4 shadow-none {CLS_CARD_MUTED}"):
                ui.label(
                    "Nenhum snapshot salvo em data/runs/. Execute uma simulação e clique em "
                    "'Salvar Snapshot Atual' quando desejar persistir."
                ).classes(f"text-sm {CLS_TEXT_MUTED}")
            return

        with ui.column().classes("w-full gap-2"):
            for summary in summaries:
                badge_label, badge_color = _safety_badge(summary)
                with ui.card().classes(f"w-full p-3 shadow-sm {CLS_CARD}"):
                    with ui.row().classes("w-full items-center justify-between flex-wrap gap-2"):
                        with ui.column().classes("gap-0.5"):
                            with ui.row().classes("items-center gap-2 flex-wrap"):
                                ui.label(summary.run_id).classes(
                                    f"text-sm font-mono font-bold {CLS_TEXT}"
                                )
                                ui.badge(badge_label, color=badge_color)
                            ui.label(
                                f"{summary.mission_name} · motor {summary.motor_name} · "
                                f"{summary.created_at_utc:%Y-%m-%d %H:%M:%S} UTC"
                            ).classes(f"text-xs {CLS_TEXT_MUTED}")
                            ui.label(
                                f"Apogeu: {summary.apogee_agl_m:,.1f} m AGL · "
                                f"Mach máx.: {summary.max_mach:.3f} · "
                                f"Margem estática mín.: "
                                f"{summary.min_static_margin_calibers:.2f} cal"
                            ).classes(f"text-xs {CLS_TEXT}")

                        with ui.row().classes("items-center gap-2"):
                            def _load(run_id: str = summary.run_id) -> None:
                                loaded = state.load_saved_run(run_id)
                                if loaded is not None:
                                    ui.notify(f"Snapshot carregado: {run_id}", type="positive")
                                    render_preview.refresh()
                                    render_current_action_card.refresh()
                                elif state.last_error:
                                    ui.notify(state.last_error, type="negative")

                            def _load_and_open(run_id: str = summary.run_id) -> None:
                                loaded = state.load_saved_run(run_id)
                                if loaded is not None:
                                    ui.navigate.to("/")
                                elif state.last_error:
                                    ui.notify(state.last_error, type="negative")

                            def _delete(run_id: str = summary.run_id) -> None:
                                if state.delete_saved_run(run_id):
                                    ui.notify(f"Snapshot removido: {run_id}", type="info")
                                    render_snapshots_list.refresh()
                                elif state.last_error:
                                    ui.notify(state.last_error, type="negative")

                            def _toggle_compare(run_id: str = summary.run_id) -> None:
                                try:
                                    state.history_state.toggle_comparison(run_id)
                                    state.notify(StateTopic.HISTORY)
                                except ValueError as exc:
                                    ui.notify(str(exc), type="warning")

                            is_compared = summary.run_id in state.history_state.comparison_run_ids
                            ui.button(
                                "Comparando" if is_compared else "Comparar",
                                icon="compare_arrows",
                                on_click=_toggle_compare,
                            ).props(
                                f"{'color=secondary' if is_compared else 'outline color=secondary'}"
                                " size=sm"
                            )
                            ui.button("Carregar", icon="download", on_click=_load).props(
                                "outline color=primary size=sm"
                            )
                            ui.button(
                                "Abrir na Simulação",
                                icon="open_in_new",
                                on_click=_load_and_open,
                            ).props("flat color=primary size=sm")
                            ui.button("Excluir", icon="delete", on_click=_delete).props(
                                "flat color=negative size=sm"
                            )

    @ui.refreshable
    def render_comparison_section() -> None:
        comp_ids = state.history_state.comparison_run_ids
        if not comp_ids:
            return
        with ui.card().classes(f"w-full p-4 shadow-sm {CLS_CARD} border-indigo-200"):
            with ui.row().classes("w-full items-center justify-between flex-wrap gap-2 mb-2"):
                ui.label("Comparação de Execuções (Com vs. Sem Air Brake)").classes(
                    f"text-base font-semibold {CLS_TEXT}"
                )
                ui.button(
                    "Limpar Comparação",
                    icon="clear_all",
                    on_click=lambda: (
                        state.history_state.clear_comparison(),
                        state.notify(StateTopic.HISTORY),
                    ),
                ).props("flat dense color=grey size=sm")

            with ui.row().classes("items-center gap-2 flex-wrap mb-2"):
                for idx, rid in enumerate(comp_ids, start=1):
                    ui.badge(f"Run {idx}: {rid}", color="secondary")

            if len(comp_ids) < 2:
                ui.label(
                    "Selecione mais 1 execução na lista acima para sobrepor Altitude AGL, "
                    "Velocidade Vertical e tabela de deltas."
                ).classes(f"text-xs {CLS_TEXT_MUTED}")
                return

            try:
                run_a = load_run_snapshot(comp_ids[0], repo_root=state.repo_root)
                run_b = load_run_snapshot(comp_ids[1], repo_root=state.repo_root)
                render_run_comparison_panel(run_a, run_b)
            except Exception as exc:
                ui.label(f"Falha ao carregar runs para comparação: {exc}").classes(
                    f"text-xs p-2 rounded {CLS_BANNER_FAIL}"
                )

    @ui.refreshable
    def render_preview() -> None:
        if state.current_result is None:
            return
        with ui.card().classes(f"w-full p-4 shadow-sm {CLS_CARD}"):
            ui.label("Prévia do Snapshot Selecionado").classes(
                f"text-base font-semibold {CLS_TEXT} mb-2"
            )
            render_simulation_metrics_summary(state.current_result)
            render_safety_panel(state.safety_preview)
            with ui.expansion(
                "Auditoria da Execução (Motor, Overrides e Foguete Executados)",
                icon="fact_check",
                value=False,
            ).classes(f"w-full mt-3 {CLS_EXPANSION}"):
                with ui.column().classes("w-full p-2"):
                    render_execution_audit_panel(state.current_audit_report)

    def _on_save_current() -> None:
        summary = state.save_current_run()
        if summary is not None:
            ui.notify(f"Snapshot salvo: {summary.run_id}", type="positive")
            render_snapshots_list.refresh()
            render_current_action_card.refresh()
        elif state.last_error:
            ui.notify(state.last_error, type="negative")
            render_snapshots_list.refresh()

    with root:
        render_current_action_card()
        render_comparison_section()
        render_snapshots_list()
        render_preview()

    def _sync_history() -> None:
        render_current_action_card.refresh()
        render_comparison_section.refresh()
        render_snapshots_list.refresh()
        render_preview.refresh()

    unsub = state.subscribe(
        _sync_history,
        topics={StateTopic.HISTORY, StateTopic.SIMULATION},
        is_alive=lambda: not root.is_deleted,
    )
    _attach_client_cleanup(unsub)
    return root


__all__ = [
    "render_history_page",
]
