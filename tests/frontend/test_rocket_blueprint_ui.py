"""Headless UI tests for the interactive 2D parametric SVG rocket blueprint."""

from __future__ import annotations

import ast
import asyncio
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import cast

import pytest
from nicegui import core, ui
from nicegui.client import Client
from nicegui.page import page

from frontend.components.rocket_blueprint import (
    build_rocket_blueprint_svg,
    find_selected_blueprint_shape,
    render_rocket_blueprint,
)
from frontend.pages.config_page import render_config_page
from frontend.state import AppState
from frontend.state.editor_state import BlueprintViewMode
from hefesto.domain import AirBrakeHardwareSpec, TubeComponent
from hefesto.services import build_working_rocket_blueprint

REPO_ROOT = Path(__file__).resolve().parents[2]


def _collect_elements(root: ui.element) -> list[ui.element]:
    elements: list[ui.element] = []

    def _walk(node: ui.element) -> None:
        elements.append(node)
        for child in node:
            _walk(child)

    _walk(root)
    return elements


def _all_html_content(root: ui.element) -> str:
    return "\n".join(
        str(getattr(el, "content", ""))
        for el in _collect_elements(root)
        if isinstance(el, ui.html)
    )


def _all_labels_text(root: ui.element) -> str:
    return "\n".join(
        str(getattr(el, "text", ""))
        for el in _collect_elements(root)
        if isinstance(el, ui.label)
    )


@pytest.mark.parametrize("view_mode", ["cutaway", "external", "ghost_diff"])
def test_blueprint_svg_renders_all_three_modes_including_minimal_rocket(
    view_mode: BlueprintViewMode,
) -> None:
    state = AppState()
    state.initialize()
    base_rocket = state.ensure_working_rocket()

    # Minimal rocket: single tube, no parachutes, no air brakes, no motor passed to blueprint
    first_tube = next(c for c in base_rocket.components if isinstance(c, TubeComponent))
    minimal = base_rocket.model_copy(
        update={
            "components": (first_tube,),
            "parachutes": (),
            "air_brakes": None,
        }
    )
    geom = build_working_rocket_blueprint(minimal, motor=None)
    baseline_geom = build_working_rocket_blueprint(base_rocket, motor=None)

    svg = build_rocket_blueprint_svg(
        geom,
        view_mode=view_mode,
        baseline_geometry=baseline_geom if view_mode == "ghost_diff" else None,
    )
    assert svg.startswith("<svg ")
    assert svg.endswith("</svg>")
    assert f'data-view-mode="{view_mode}"' in svg
    assert 'data-component-id="nose_cone"' in svg
    if view_mode == "external":
        assert 'data-layer="internal"' not in svg
    else:
        assert 'data-layer="internal"' in svg
    if view_mode == "ghost_diff":
        assert 'data-layer="ghost_baseline"' in svg


def test_blueprint_bidirectional_selection_and_live_tube_edit_updates_svg() -> None:
    async def _scenario() -> None:
        core.loop = asyncio.get_running_loop()
        state = AppState()
        state.initialize()

        with Client(page("/test-blueprint-ui")) as client:
            with client.content:
                card = render_rocket_blueprint(state)

            initial_svg = _all_html_content(card)
            assert "<svg " in initial_svg
            assert 'data-selected="true"' not in initial_svg

            # Select component via editor_state -> emits EDITOR and refreshes SVG + summary
            state.editor_state.select_blueprint_component("component:0")
            await asyncio.sleep(0)
            selected_svg = _all_html_content(card)
            assert 'data-component-id="component:0"' in selected_svg
            assert 'data-selected="true"' in selected_svg
            assert "#7C3AED" in selected_svg

            labels_text = _all_labels_text(card)
            assert "Peça selecionada:" in labels_text
            assert "Avionics Module" in labels_text

            # Editing tube length updates working rocket and immediately changes SVG
            rocket = state.ensure_working_rocket()
            first_tube = cast(TubeComponent, rocket.components[0])
            longer_tube = first_tube.model_copy(update={"length_m": first_tube.length_m + 0.40})
            updated = rocket.model_copy(
                update={"components": (longer_tube, *rocket.components[1:])}
            )
            state.update_working_rocket(updated)
            await asyncio.sleep(0)
            updated_svg = _all_html_content(card)
            assert updated_svg != selected_svg

            # Switch view mode via editor_state -> SVG reflects external mode
            state.editor_state.set_blueprint_view_mode("external")
            await asyncio.sleep(0)
            ext_svg = _all_html_content(card)
            assert 'data-view-mode="external"' in ext_svg
            assert 'data-layer="internal"' not in ext_svg

            # Helper lookup returns None when cleared
            state.editor_state.select_blueprint_component(None)
            await asyncio.sleep(0)
            geom = build_working_rocket_blueprint(updated, motor=updated.motor)
            assert (
                find_selected_blueprint_shape(geom, state.editor_state.selected_component_id)
                is None
            )

            # Config page renders cleanly with blueprint integrated
            with client.content:
                cfg_root = render_config_page(state)
            assert "<svg " in _all_html_content(cfg_root)

    asyncio.run(_scenario())


def test_app_state_facade_has_no_blueprint_properties_or_methods() -> None:
    state_init = REPO_ROOT / "frontend" / "state" / "__init__.py"
    tree = ast.parse(state_init.read_text(encoding="utf-8"), filename=str(state_init))
    app_state_cls = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "AppState"
    )
    blueprint_members = [
        node.name
        for node in app_state_cls.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and "blueprint" in node.name.lower()
    ]
    assert blueprint_members == []


def test_blueprint_svg_escapes_xml_html_injection_and_parses_as_valid_xml() -> None:
    state = AppState()
    state.initialize()
    rocket = state.ensure_working_rocket()
    malicious_name = '<script>alert("xss")</script> & \' >'
    first_tube = cast(TubeComponent, rocket.components[0]).model_copy(
        update={"name": malicious_name}
    )
    adversarial_rocket = rocket.model_copy(
        update={
            "nose_cone": rocket.nose_cone.model_copy(update={"name": malicious_name}),
            "fins": rocket.fins.model_copy(update={"name": malicious_name}),
            "components": (first_tube, *rocket.components[1:]),
            "air_brakes": AirBrakeHardwareSpec(name=malicious_name, reference_area_m2=0.012),
        }
    )
    geom = build_working_rocket_blueprint(adversarial_rocket, motor=adversarial_rocket.motor)
    svg = build_rocket_blueprint_svg(geom, view_mode="cutaway", selected_component_id="component:0")

    root = ET.fromstring(svg)
    assert root.tag.endswith("svg")
    # Zero unescaped <script> elements in parsed XML tree.
    assert not any(el.tag.lower().endswith("script") for el in root.iter())
    assert "<script>" not in svg


def test_blueprint_ghost_diff_edge_cases_and_obsolete_selection() -> None:
    state = AppState()
    state.initialize()
    base = state.ensure_working_rocket()
    first_tube = cast(TubeComponent, base.components[0])

    # Shorter and longer rockets vs baseline.
    shorter = base.model_copy(
        update={
            "components": (
                first_tube.model_copy(update={"length_m": max(0.05, first_tube.length_m * 0.4)}),
                *base.components[1:],
            )
        }
    )
    longer = base.model_copy(
        update={
            "components": (
                first_tube.model_copy(update={"length_m": first_tube.length_m + 1.2}),
                *base.components[1:],
            )
        }
    )
    g_base = build_working_rocket_blueprint(base, motor=base.motor)
    g_short = build_working_rocket_blueprint(shorter, motor=shorter.motor)
    g_long = build_working_rocket_blueprint(longer, motor=longer.motor)

    # ghost_diff with baseline=None must not crash and omits ghost_baseline layer.
    svg_no_base = build_rocket_blueprint_svg(
        g_short, view_mode="ghost_diff", baseline_geometry=None
    )
    assert 'data-layer="ghost_baseline"' not in svg_no_base
    ET.fromstring(svg_no_base)

    # Shorter and longer vs baseline both produce valid XML with ghost_baseline.
    for cur_geom in (g_short, g_long):
        svg_diff = build_rocket_blueprint_svg(
            cur_geom,
            view_mode="ghost_diff",
            baseline_geometry=g_base,
            selected_component_id="component:999_obsolete",
        )
        assert 'data-layer="ghost_baseline"' in svg_diff
        assert 'data-selected="true"' not in svg_diff
        ET.fromstring(svg_diff)


def test_blueprint_dom_click_listener_dispatches_selection_via_nicegui_event() -> None:
    async def _scenario() -> None:
        prev_loop = core.loop
        core.loop = asyncio.get_running_loop()
        try:
            state = AppState()
            state.initialize()
            with Client(page("/test-blueprint-dom-click")) as client:
                with client.content:
                    card = render_rocket_blueprint(state)

                html_elems = [el for el in _collect_elements(card) if isinstance(el, ui.html)]
                assert html_elems
                svg_host = html_elems[0]

                click_listeners = [
                    listener
                    for listener in svg_host._event_listeners.values()
                    if listener.type == "click"
                ]
                assert len(click_listeners) == 1
                listener = click_listeners[0]
                assert listener.js_handler is not None
                assert "data-component-id" in listener.js_handler
                assert "emit(" in listener.js_handler

                # Simulate real NiceGUI socket event payload emitted by js_handler.
                client.handle_event(
                    {
                        "id": svg_host.id,
                        "listener_id": listener.id,
                        "args": ['"component:0"'],
                    }
                )
                await asyncio.sleep(0)
                assert state.editor_state.selected_component_id == "component:0"

                # Simulate clicking empty canvas (emits null -> clears selection).
                html_after = [el for el in _collect_elements(card) if isinstance(el, ui.html)][0]
                listener_after = next(
                    item
                    for item in html_after._event_listeners.values()
                    if item.type == "click"
                )
                client.handle_event(
                    {
                        "id": html_after.id,
                        "listener_id": listener_after.id,
                        "args": ["null"],
                    }
                )
                await asyncio.sleep(0)
                cleared_id: str | None = state.editor_state.selected_component_id
                assert cleared_id is None
        finally:
            core.loop = prev_loop

    asyncio.run(_scenario())
