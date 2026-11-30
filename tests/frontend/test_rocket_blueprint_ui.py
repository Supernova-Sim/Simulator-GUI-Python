"""Headless UI tests for the interactive 2D parametric SVG rocket blueprint."""

from __future__ import annotations

import ast
import asyncio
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
from hefesto.domain import TubeComponent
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
