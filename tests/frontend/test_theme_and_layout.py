"""Phase 6A tests: theme tokens, Watchpoint formatting, and desktop workbench layouts."""

from __future__ import annotations

from datetime import UTC, datetime

from nicegui import Client, ui
from nicegui.page import page

from frontend.components.debug_inspector import (
    format_watchpoint_summary,
    render_debug_inspector_panel,
)
from frontend.pages import (
    render_assets_page,
    render_config_page,
    render_history_page,
    render_simulation_page,
)
from frontend.state import create_app_state
from frontend.theme import (
    DEFAULT_THEME_MODE,
    build_theme_css,
    get_plotly_theme,
)
from hefesto.domain import (
    CalculationTrace,
    FlightResult,
    SimulationResult,
    TraceStage,
    TraceStep,
    WatchpointAlert,
)


def _sample_result_with_watchpoint() -> SimulationResult:
    wp = WatchpointAlert(
        watchpoint_id="wp_case_fs",
        label="Fator de segurança abaixo do limite",
        condition="FS < 1.5",
        observed_value=1.5924782468912345,
        threshold_value=1.500000000000001,
        unit="",
        severity="warn",
        stage_id="safety_flutter",
    )
    trace = CalculationTrace(
        mode="simulation",
        stages=(
            TraceStage(
                stage_id="safety_flutter",
                title="Segurança",
                status="warn",
                duration_ms=1.2,
                steps=(
                    TraceStep(
                        step_id="safety.case_fs",
                        label="Fator de segurança",
                        symbol="FS",
                        formula="sigma_y / sigma_h",
                        substituted="276e6 / 173.3e6",
                        value=1.5924782468912345,
                        unit="",
                        status="warn",
                        source_ref="physics/safety.py",
                    ),
                ),
            ),
        ),
        watchpoints=(wp,),
        total_duration_ms=1.2,
    )
    return SimulationResult(
        run_id="run_theme_layout_01",
        created_at_utc=datetime(2026, 11, 30, 12, 0, tzinfo=UTC),
        mission_name="Hefesto Layout Test",
        motor_name="hefesto_v1_motor",
        flight=FlightResult(
            apogee_agl_m=2850.0,
            apogee_msl_m=3400.0,
            apogee_time_s=24.5,
            flight_time_s=112.0,
            max_speed_ms=265.0,
            max_mach=0.78,
            rail_exit_velocity_ms=24.5,
            min_static_margin_calibers=2.1,
            total_impulse_ns=12500.0,
            dry_mass_kg=18.2,
        ),
        calculation_trace=trace,
    )


def test_theme_css_and_plotly_palettes_light_and_dark() -> None:
    assert DEFAULT_THEME_MODE == "light"

    light_css = build_theme_css("light")
    dark_css = build_theme_css("dark")

    for css in (light_css, dark_css):
        assert "--hefesto-bg:" in css
        assert "--hefesto-surface:" in css
        assert "--hefesto-text:" in css
        assert '[data-theme="light"]' in css
        assert '[data-theme="dark"]' in css
        assert ".hefesto-card" in css
        assert ".hefesto-scroll-list" in css

    assert light_css != dark_css

    light_plotly = get_plotly_theme("light")
    dark_plotly = get_plotly_theme("dark")
    assert light_plotly.template == "plotly_white"
    assert dark_plotly.template == "plotly_dark"
    assert light_plotly.paper_bgcolor != dark_plotly.paper_bgcolor


def test_watchpoint_summary_formats_raw_floats_cleanly() -> None:
    result = _sample_result_with_watchpoint()
    assert result.calculation_trace is not None
    wp = result.calculation_trace.watchpoints[0]

    summary = format_watchpoint_summary(wp)
    assert "1.59247824689" not in summary
    assert "1.50000000000" not in summary
    assert "1.5925" in summary
    assert "1.5" in summary

    state = create_app_state(initialize=True)
    state.run_state.last_result = result

    with Client(page("/test-watchpoint-format")) as client:
        with client.content:
            host = render_debug_inspector_panel(state)
        texts = [
            getattr(el, "text", "")
            for el in host.descendants()
            if isinstance(el, ui.label)
        ]
        assert any("obs: 1.5925" in text for text in texts)
        assert not any("1.59247824689" in text for text in texts)
    client.delete()


def test_workbench_layouts_render_cleanly_for_all_four_pages() -> None:
    state = create_app_state(initialize=True)
    state.run_state.last_result = _sample_result_with_watchpoint()

    # 1. Simulation page (/): split-view + 3 result tabs
    with Client(page("/test-workbench-sim")) as client:
        with client.content:
            sim_root = render_simulation_page(state)
        all_classes = " ".join(
            " ".join(el._classes) for el in sim_root.descendants()
        )
        assert "lg:grid-cols-12" in all_classes
        assert "lg:col-span-4" in all_classes
        assert "lg:col-span-8" in all_classes
        tab_labels = [
            str(el._props.get("label", ""))
            for el in sim_root.descendants()
            if isinstance(el, ui.tab)
        ]
        assert "Gráficos & Telemetria" in tab_labels
        assert "Segurança Motor & Voo" in tab_labels
        assert "Auditoria de Execução" in tab_labels
        sim_root.delete()
    client.delete()

    # 2. Config page (/config): sticky Blueprint + 6 section tabs + exactly 4 listeners
    with Client(page("/test-workbench-cfg")) as client:
        with client.content:
            cfg_root = render_config_page(state)
        assert state.listener_count == 4
        cfg_classes = " ".join(
            " ".join(el._classes) for el in cfg_root.descendants()
        )
        assert "hefesto-sticky-panel" in cfg_classes
        cfg_tabs = [
            str(el._props.get("label", ""))
            for el in cfg_root.descendants()
            if isinstance(el, ui.tab)
        ]
        assert cfg_tabs == [
            "Estrutura",
            "Ogiva, Aletas & Recuperação",
            "Aerodinâmica (Cd)",
            "Air Brakes",
            "Motor & Carcaça",
            "Missão & Saídas",
        ]
        cfg_root.delete()
    client.delete()

    # 3. Assets page (/assets): preserves exactly 4 tabs
    with Client(page("/test-workbench-assets")) as client:
        with client.content:
            assets_root = render_assets_page(state)
        assets_tabs = [el for el in assets_root.descendants() if isinstance(el, ui.tab)]
        assert len(assets_tabs) == 4
        assets_root.delete()
    client.delete()

    # 4. History page (/history): audit expansion collapsed by default (value=False)
    with Client(page("/test-workbench-history")) as client:
        with client.content:
            hist_root = render_history_page(state)
        expansions = [
            el for el in hist_root.descendants() if isinstance(el, ui.expansion)
        ]
        assert len(expansions) == 1
        assert expansions[0].value is False
        hist_root.delete()
    client.delete()
