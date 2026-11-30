"""Frontend UI tests for Barrowman CP, placement overlay SVG, and Air Brakes assistant."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

from nicegui import Client
from nicegui.page import page

from frontend.components.rocket_blueprint import build_rocket_blueprint_svg
from frontend.pages.config_page import render_config_page
from frontend.state import create_app_state
from hefesto.domain import (
    AirBrakeHardwareSpec,
    AxialExclusionZone,
    FreeAxialBay,
)
from hefesto.services import (
    analyze_working_air_brake_placement,
    build_working_rocket_blueprint,
    load_rocket_spec,
)


def _seed_workspace(tmp_path: Path) -> Path:
    repo_root = Path(__file__).resolve().parents[2]
    data_src = repo_root / "data"
    data_dst = tmp_path / "data"
    data_dst.symlink_to(data_src)
    return tmp_path


def test_blueprint_auto_renders_cp_and_placement_overlay_produces_valid_xml() -> None:
    ab_hw = AirBrakeHardwareSpec(name='AB <Main> & "1"', reference_area_m2=0.012)
    rocket = load_rocket_spec("hefesto_v1").model_copy(update={"air_brakes": ab_hw})
    geometry = build_working_rocket_blueprint(rocket, motor=rocket.motor)
    assert any(m.kind == "cp" for m in geometry.markers)

    base_report = analyze_working_air_brake_placement(rocket, motor=rocket.motor)
    # Inject special XML characters in a zone label to verify strict escaping.
    tricky_zone = AxialExclusionZone(
        zone_id='custom:<&>"0',
        label='Payload <A> & "B"',
        reason="custom",
        x_start_m=0.80,
        x_end_m=0.90,
        severity="hard",
    )
    tricky_bay = FreeAxialBay(
        bay_id='bay:<1>&"x"',
        x_start_m=1.00,
        x_end_m=1.40,
        length_m=0.40,
        usable_center_min_m=1.08,
        usable_center_max_m=1.32,
    )
    report = base_report.model_copy(
        update={
            "exclusion_zones": (*base_report.exclusion_zones, tricky_zone),
            "free_bays": (tricky_bay, *base_report.free_bays),
        }
    )

    svg = build_rocket_blueprint_svg(
        geometry,
        view_mode="cutaway",
        selected_component_id="air_brake",
        placement_report=report,
    )
    root = ET.fromstring(svg)
    assert root.tag.endswith("svg")
    assert "#7C3AED" in svg
    assert 'data-layer="air_brake_placement_overlay"' in svg
    assert "Payload &lt;A&gt; &amp; &quot;B&quot;" in svg


def test_apply_recommended_position_shifts_air_brake_polygon_and_keeps_four_listeners(
    tmp_path: Path,
) -> None:
    root_dir = _seed_workspace(tmp_path)
    state = create_app_state(repo_root=str(root_dir), initialize=True)
    state.ensure_working_rocket()

    # Install hardware with an explicit initial axial position far from recommendation.
    state.editor_state.set_air_brake_axial_position(
        0.75,
        selected_rocket_id=state.catalog_state.selected_rocket_id,
        selected_motor_id=state.catalog_state.selected_motor_id,
    )
    rocket_before = state.editor_state.working_rocket_spec
    assert rocket_before is not None
    geom_before = build_working_rocket_blueprint(rocket_before, motor=rocket_before.motor)
    ab_before_x = sum(
        x for s in geom_before.shapes if s.component_kind == "air_brake" for x, _ in s.points_m
    ) / sum(len(s.points_m) for s in geom_before.shapes if s.component_kind == "air_brake")

    cand = state.editor_state.apply_recommended_air_brake_position(
        "closest",
        selected_rocket_id=state.catalog_state.selected_rocket_id,
        selected_motor_id=state.catalog_state.selected_motor_id,
    )
    rocket_after = state.editor_state.working_rocket_spec
    assert rocket_after is not None
    assert rocket_after.air_brakes is not None
    assert rocket_after.air_brakes.axial_position_m == cand.axial_position_m

    geom_after = build_working_rocket_blueprint(rocket_after, motor=rocket_after.motor)
    ab_after_x = sum(
        x for s in geom_after.shapes if s.component_kind == "air_brake" for x, _ in s.points_m
    ) / sum(len(s.points_m) for s in geom_after.shapes if s.component_kind == "air_brake")
    assert abs(ab_after_x - cand.axial_position_m) < 1e-6
    assert abs(ab_after_x - ab_before_x) > 0.05

    # Verify /config still mounts with exactly 4 listeners even with Air Brakes & overlay active.
    state.editor_state.set_show_air_brake_placement_overlay(True)
    cfg_page = page("/test-ab-placement-config")
    with Client(cfg_page) as client:
        cfg_root = render_config_page(state)
        assert state.listener_count == 4
        cfg_root.delete()
        assert state.listener_count == 0
    client.delete()
