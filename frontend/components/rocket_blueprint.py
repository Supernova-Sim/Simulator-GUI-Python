"""Interactive 2D parametric SVG rocket blueprint viewer for NiceGUI."""

from __future__ import annotations

import html
from collections.abc import Callable
from typing import TYPE_CHECKING, Final

from nicegui import context, ui
from nicegui.events import GenericEventArguments

from frontend.state.editor_state import BlueprintViewMode
from frontend.state.topics import StateTopic
from hefesto.domain import (
    AirBrakePlacementReport,
    BlueprintComponentKind,
    BlueprintMarker,
    BlueprintMarkerKind,
    BlueprintPolygon,
    RocketBlueprintGeometry,
)
from hefesto.services import (
    analyze_working_air_brake_placement,
    build_working_rocket_blueprint,
    compute_working_rocket_stability,
)

if TYPE_CHECKING:
    from frontend.state import AppState

BLUEPRINT_VIEW_MODE_OPTIONS: Final[dict[BlueprintViewMode, str]] = {
    "cutaway": "Corte (Cutaway)",
    "external": "Externo",
    "ghost_diff": "Comparação (Ghost Diff)",
}

_KIND_LABELS_PT: Final[dict[BlueprintComponentKind, str]] = {
    "nose_cone": "Ogiva",
    "body_tube": "Tubo / Anel Estrutural",
    "transition": "Transição",
    "fin_set": "Conjunto de Aletas",
    "motor_casing": "Carcaça do Motor",
    "propellant_grain": "Grão Propelente",
    "parachute": "Paraquedas",
    "point_mass": "Massa Pontual",
    "rail_buttons": "Botões de Trilho",
    "air_brake": "Air Brake",
}

_KIND_STYLES: Final[dict[BlueprintComponentKind, tuple[str, str, float]]] = {
    # (fill_color, stroke_color, fill_opacity)
    "nose_cone": ("#1E293B", "#E2E8F0", 0.55),
    "body_tube": ("#1E293B", "#CBD5E1", 0.35),
    "transition": ("#1E293B", "#CBD5E1", 0.45),
    "fin_set": ("#334155", "#E2E8F0", 0.78),
    "motor_casing": ("#475569", "#94A3B8", 0.88),
    "propellant_grain": ("#D97706", "#FBBF24", 0.78),
    "parachute": ("#0284C7", "#38BDF8", 0.65),
    "point_mass": ("#059669", "#34D399", 0.78),
    "rail_buttons": ("#64748B", "#F8FAFC", 0.90),
    "air_brake": ("#DB2777", "#F472B6", 0.85),
}

_MARKER_COLORS: Final[dict[BlueprintMarkerKind, str]] = {
    "cg_dry": "#FACC15",
    "cg_loaded": "#FB923C",
    "cp": "#22D3EE",
}

_SELECTED_FILL = "#7C3AED"
_SELECTED_STROKE = "#C4B5FD"


def _attach_client_cleanup(unsubscribe: Callable[[], None]) -> None:
    try:
        context.client.on_delete(unsubscribe)
    except RuntimeError:
        return


def _format_svg_points(
    points_m: tuple[tuple[float, float], ...],
    *,
    pad_left: float,
    center_y: float,
    scale_x: float,
    scale_y: float,
) -> str:
    return " ".join(
        f"{pad_left + x_m * scale_x:.2f},{center_y - y_m * scale_y:.2f}"
        for x_m, y_m in points_m
    )


def _render_marker_svg(
    marker: BlueprintMarker,
    *,
    pad_left: float,
    center_y: float,
    scale_x: float,
    top_y: float,
    bottom_y: float,
    label_y: float,
    ghost: bool = False,
) -> str:
    cx = pad_left + marker.x_axial_m * scale_x
    color = "#64748B" if ghost else _MARKER_COLORS[marker.kind]
    opacity = "0.55" if ghost else "0.95"
    dash = ' stroke-dasharray="3 3"' if ghost else ' stroke-dasharray="4 2"'
    esc_label = html.escape(marker.label)
    parts = [
        f'<line x1="{cx:.2f}" y1="{top_y:.2f}" x2="{cx:.2f}" y2="{bottom_y:.2f}" '
        f'stroke="{color}" stroke-width="1.2" opacity="{opacity}"{dash} />'
    ]
    if marker.kind == "cp":
        pts = (
            f"{cx:.2f},{center_y - 6:.2f} {cx + 6:.2f},{center_y:.2f} "
            f"{cx:.2f},{center_y + 6:.2f} {cx - 6:.2f},{center_y:.2f}"
        )
        parts.append(
            f'<polygon points="{pts}" fill="{color}" fill-opacity="{opacity}" '
            f'stroke="#0F172A" stroke-width="1"><title>{esc_label}</title></polygon>'
        )
    else:
        parts.append(
            f'<circle cx="{cx:.2f}" cy="{center_y:.2f}" r="5.5" fill="{color}" '
            f'fill-opacity="{opacity}" stroke="#0F172A" stroke-width="1.2">'
            f"<title>{esc_label}</title></circle>"
        )
    if not ghost:
        parts.append(
            f'<text x="{cx:.2f}" y="{label_y:.2f}" text-anchor="middle" '
            f'fill="{color}" font-size="10" font-family="ui-monospace, monospace" '
            f'font-weight="600">{esc_label}</text>'
        )
    return "".join(parts)


def _render_placement_overlay_svg(
    report: AirBrakePlacementReport,
    *,
    pad_left: float,
    scale_x: float,
    top_y: float,
    bottom_y: float,
) -> str:
    """Render translucent blocked zones, free bays, and optimal x_ab* marker on the SVG."""
    band_h = max(12.0, bottom_y - top_y)
    parts: list[str] = ['<g data-layer="air_brake_placement_overlay">']

    for zone in report.exclusion_zones:
        x0 = pad_left + zone.x_start_m * scale_x
        x1 = pad_left + zone.x_end_m * scale_x
        w = max(2.0, x1 - x0)
        is_hard = zone.severity == "hard"
        fill = "#EF4444" if is_hard else "#F59E0B"
        stroke = "#F87171" if is_hard else "#FBBF24"
        opacity = "0.18" if is_hard else "0.22"
        kind_tag = "Bloqueada" if is_hard else "Alerta"
        title = html.escape(
            f"{kind_tag} ({zone.reason}): {zone.label} "
            f"[{zone.x_start_m:.3f}, {zone.x_end_m:.3f}] m"
        )
        esc_zid = html.escape(zone.zone_id, quote=True)
        parts.append(
            f'<rect x="{x0:.2f}" y="{top_y:.2f}" width="{w:.2f}" height="{band_h:.2f}" '
            f'fill="{fill}" fill-opacity="{opacity}" stroke="{stroke}" stroke-width="0.8" '
            f'stroke-dasharray="3 2" data-zone-id="{esc_zid}" pointer-events="all">'
            f"<title>{title}</title></rect>"
        )

    for bay in report.free_bays:
        x0 = pad_left + bay.x_start_m * scale_x
        x1 = pad_left + bay.x_end_m * scale_x
        w = max(2.0, x1 - x0)
        title = html.escape(
            f"Baia Livre {bay.bay_id}: [{bay.x_start_m:.3f}, {bay.x_end_m:.3f}] m "
            f"(L={bay.length_m * 1000.0:.0f} mm · centro útil "
            f"[{bay.usable_center_min_m:.3f}, {bay.usable_center_max_m:.3f}] m)"
        )
        esc_bid = html.escape(bay.bay_id, quote=True)
        parts.append(
            f'<rect x="{x0:.2f}" y="{top_y:.2f}" width="{w:.2f}" height="{band_h:.2f}" '
            f'fill="#10B981" fill-opacity="0.16" stroke="#34D399" stroke-width="1.2" '
            f'stroke-dasharray="4 2" data-bay-id="{esc_bid}" pointer-events="all">'
            f"<title>{title}</title></rect>"
        )

    rec = report.recommended_closest
    if rec is not None:
        rx = pad_left + rec.axial_position_m * scale_x
        cg_x = pad_left + rec.burnout_cg_after_m * scale_x
        delta_mm = rec.offset_from_burnout_cg_m * 1000.0
        rec_label = html.escape(f"x_ab*={rec.axial_position_m:.3f}m (Δ={delta_mm:+.0f}mm)")
        parts.append(
            f'<line x1="{rx:.2f}" y1="{top_y:.2f}" x2="{rx:.2f}" y2="{bottom_y:.2f}" '
            f'stroke="#E879F9" stroke-width="1.8" stroke-dasharray="5 3" />'
        )
        if abs(rx - cg_x) > 3.0:
            callout_y = top_y + 14.0
            parts.append(
                f'<line x1="{cg_x:.2f}" y1="{callout_y:.2f}" x2="{rx:.2f}" y2="{callout_y:.2f}" '
                f'stroke="#E879F9" stroke-width="1.2" />'
            )
        parts.append(
            f'<text x="{rx:.2f}" y="{top_y + 11.0:.2f}" text-anchor="middle" '
            f'fill="#F0ABFC" font-size="9.5" font-family="ui-monospace, monospace" '
            f'font-weight="600">{rec_label}</text>'
        )

    parts.append("</g>")
    return "".join(parts)


def build_rocket_blueprint_svg(
    geometry: RocketBlueprintGeometry,
    *,
    view_mode: BlueprintViewMode = "cutaway",
    selected_component_id: str | None = None,
    baseline_geometry: RocketBlueprintGeometry | None = None,
    placement_report: AirBrakePlacementReport | None = None,
    width_px: int = 960,
    height_px: int = 300,
) -> str:
    """Render RocketBlueprintGeometry into a responsive dark-academic 2D SVG string."""
    pad_left = 44.0
    pad_right = 44.0
    pad_top = 42.0
    pad_bottom = 48.0
    plot_w = max(120.0, float(width_px) - pad_left - pad_right)
    plot_h = max(80.0, float(height_px) - pad_top - pad_bottom)
    center_y = pad_top + plot_h / 2.0

    max_len = geometry.total_length_m
    max_rad = geometry.max_radius_m
    if view_mode == "ghost_diff" and baseline_geometry is not None:
        max_len = max(max_len, baseline_geometry.total_length_m)
        max_rad = max(max_rad, baseline_geometry.max_radius_m)

    scale_x = plot_w / max(max_len, 1e-3)
    # Keep radial features legible even on slender rockets without exceeding plot height.
    uniform_scale = min(scale_x, (plot_h * 0.44) / max(max_rad, 1e-3))
    scale_y = min((plot_h * 0.44) / max(max_rad, 1e-3), uniform_scale * 1.45)

    svg_parts: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width_px} {height_px}" '
        f'data-view-mode="{html.escape(view_mode)}" '
        f'class="w-full h-auto block rounded-lg select-none" '
        f'style="background:#0F172A;border:1px solid #1E293B;">',
        "<defs>",
        '<pattern id="hefesto-grid-minor" width="20" height="20" patternUnits="userSpaceOnUse">'
        '<path d="M 20 0 L 0 0 0 20" fill="none" stroke="#1E293B" stroke-width="0.6" />'
        "</pattern>",
        '<pattern id="hefesto-grid-major" width="100" height="100" patternUnits="userSpaceOnUse">'
        '<rect width="100" height="100" fill="url(#hefesto-grid-minor)" />'
        '<path d="M 100 0 L 0 0 0 100" fill="none" stroke="#334155" stroke-width="0.9" />'
        "</pattern>",
        '<pattern id="hefesto-cutaway-hatch" width="8" height="8" patternUnits="userSpaceOnUse" '
        'patternTransform="rotate(45)">'
        '<line x1="0" y1="0" x2="0" y2="8" stroke="#94A3B8" stroke-width="1.2" opacity="0.28" />'
        "</pattern>",
        "</defs>",
        (
            f'<rect x="0" y="0" width="{width_px}" height="{height_px}" '
            f'fill="url(#hefesto-grid-major)" />'
        ),
        # Centerline
        f'<line x1="{pad_left - 14:.1f}" y1="{center_y:.2f}" '
        f'x2="{width_px - pad_right + 14:.1f}" y2="{center_y:.2f}" '
        f'stroke="#475569" stroke-width="1" stroke-dasharray="8 4" />',
    ]

    # Ghost baseline overlay (behind current rocket)
    if view_mode == "ghost_diff" and baseline_geometry is not None:
        svg_parts.append('<g data-layer="ghost_baseline">')
        for g_shape in baseline_geometry.shapes:
            if g_shape.layer != "external":
                continue
            pts = _format_svg_points(
                g_shape.points_m,
                pad_left=pad_left,
                center_y=center_y,
                scale_x=scale_x,
                scale_y=scale_y,
            )
            svg_parts.append(
                f'<polygon points="{pts}" fill="none" stroke="#64748B" '
                f'stroke-width="1.4" stroke-dasharray="6 4" opacity="0.7" />'
            )
        for g_marker in baseline_geometry.markers:
            svg_parts.append(
                _render_marker_svg(
                    g_marker,
                    pad_left=pad_left,
                    center_y=center_y,
                    scale_x=scale_x,
                    top_y=pad_top + 10.0,
                    bottom_y=height_px - pad_bottom - 4.0,
                    label_y=pad_top - 6.0,
                    ghost=True,
                )
            )
        svg_parts.append("</g>")

    # Air-brake placement overlay (behind vehicle shapes so component click targets stay on top)
    if placement_report is not None:
        svg_parts.append(
            _render_placement_overlay_svg(
                placement_report,
                pad_left=pad_left,
                scale_x=scale_x,
                top_y=pad_top + 4.0,
                bottom_y=height_px - pad_bottom - 4.0,
            )
        )

    # Visible shapes ordered: external -> internal -> control
    layer_order = (
        ("external", "control")
        if view_mode == "external"
        else ("external", "internal", "control")
    )
    for layer_name in layer_order:
        svg_parts.append(f'<g data-layer="{layer_name}">')
        for shape in geometry.shapes:
            if shape.layer != layer_name:
                continue
            is_selected = (
                selected_component_id is not None and shape.component_id == selected_component_id
            )
            base_fill, base_stroke, base_opacity = _KIND_STYLES[shape.component_kind]
            if view_mode == "external" and shape.layer == "external":
                base_opacity = min(0.92, base_opacity + 0.35)
            fill = _SELECTED_FILL if is_selected else base_fill
            stroke = _SELECTED_STROKE if is_selected else base_stroke
            fill_opacity = 0.42 if is_selected else base_opacity
            stroke_w = "2.5" if is_selected else ("1.5" if shape.layer == "external" else "1.1")
            pts = _format_svg_points(
                shape.points_m,
                pad_left=pad_left,
                center_y=center_y,
                scale_x=scale_x,
                scale_y=scale_y,
            )
            esc_id = html.escape(shape.component_id, quote=True)
            esc_kind = html.escape(shape.component_kind, quote=True)
            esc_title = html.escape(f"{shape.label} — {shape.metadata_summary}")
            selected_attr = ' data-selected="true"' if is_selected else ""
            svg_parts.append(
                f'<polygon points="{pts}" fill="{fill}" fill-opacity="{fill_opacity:.2f}" '
                f'stroke="{stroke}" stroke-width="{stroke_w}" '
                f'data-component-id="{esc_id}" data-component-kind="{esc_kind}"'
                f'{selected_attr} style="cursor:pointer;">'
                f"<title>{esc_title}</title></polygon>"
            )
            if (
                shape.layer == "internal"
                and shape.component_kind in {"motor_casing", "body_tube"}
                and not is_selected
            ):
                svg_parts.append(
                    f'<polygon points="{pts}" fill="url(#hefesto-cutaway-hatch)" '
                    f'stroke="none" pointer-events="none" />'
                )
        svg_parts.append("</g>")

    # CG / CP markers
    marker_y_offsets = {
        "cg_dry": pad_top - 18.0,
        "cg_loaded": pad_top - 5.0,
        "cp": height_px - pad_bottom + 36.0,
    }
    svg_parts.append('<g data-layer="markers">')
    for marker in geometry.markers:
        svg_parts.append(
            _render_marker_svg(
                marker,
                pad_left=pad_left,
                center_y=center_y,
                scale_x=scale_x,
                top_y=pad_top + 4.0,
                bottom_y=height_px - pad_bottom - 4.0,
                label_y=marker_y_offsets.get(marker.kind, pad_top - 8.0),
            )
        )
    svg_parts.append("</g>")

    # Scale ruler along bottom
    ruler_y = height_px - pad_bottom + 10.0
    x_end_px = pad_left + geometry.total_length_m * scale_x
    svg_parts.append('<g data-layer="ruler">')
    svg_parts.append(
        f'<line x1="{pad_left:.2f}" y1="{ruler_y:.2f}" x2="{x_end_px:.2f}" y2="{ruler_y:.2f}" '
        f'stroke="#94A3B8" stroke-width="1.2" />'
    )
    for tick in geometry.scale_bars_m:
        tx = pad_left + tick * scale_x
        svg_parts.append(
            f'<line x1="{tx:.2f}" y1="{ruler_y - 4:.2f}" x2="{tx:.2f}" y2="{ruler_y + 4:.2f}" '
            f'stroke="#94A3B8" stroke-width="1.1" />'
        )
        svg_parts.append(
            f'<text x="{tx:.2f}" y="{ruler_y + 16:.2f}" text-anchor="middle" '
            f'fill="#94A3B8" font-size="10" font-family="ui-monospace, monospace">'
            f"{tick:.2f} m</text>"
        )
    svg_parts.append("</g>")

    svg_parts.append("</svg>")
    return "".join(svg_parts)


def find_selected_blueprint_shape(
    geometry: RocketBlueprintGeometry,
    selected_component_id: str | None,
) -> BlueprintPolygon | None:
    """Return the first BlueprintPolygon matching selected_component_id, or None."""
    if not selected_component_id:
        return None
    return next(
        (shape for shape in geometry.shapes if shape.component_id == selected_component_id),
        None,
    )


def render_rocket_blueprint(state: AppState) -> ui.card:
    """Render the interactive 2D parametric rocket blueprint card synchronized with editor_state."""
    state.editor_state.bind_topic_notifier(state.notify)

    card = ui.card().classes(
        "w-full p-4 shadow-sm bg-slate-950 border border-slate-800 text-slate-100"
    )

    @ui.refreshable
    def render_body() -> None:
        rocket = state.editor_state.ensure_working_rocket(
            state.catalog_state.selected_rocket_id,
            state.catalog_state.selected_motor_id,
        )
        view_mode = state.editor_state.blueprint_view_mode
        selected_id = state.editor_state.selected_component_id
        geometry = build_working_rocket_blueprint(rocket, motor=rocket.motor)
        baseline_rocket = state.editor_state.baseline_blueprint_snapshot
        baseline_geometry = (
            build_working_rocket_blueprint(baseline_rocket, motor=baseline_rocket.motor)
            if view_mode == "ghost_diff" and baseline_rocket is not None
            else None
        )
        placement_report: AirBrakePlacementReport | None = None
        if state.editor_state.show_air_brake_placement_overlay:
            try:
                placement_report = analyze_working_air_brake_placement(rocket, motor=rocket.motor)
            except ValueError:
                placement_report = None
        stability_text = ""
        try:
            stability = compute_working_rocket_stability(rocket, motor=rocket.motor)
            loaded_part = (
                f" · SM carregado={stability.static_margin_loaded_cal:.2f} cal"
                if stability.static_margin_loaded_cal is not None
                else ""
            )
            stability_text = (
                f" · CP={stability.cp_axial_m:.3f} m · "
                f"SM seco={stability.static_margin_dry_cal:.2f} cal{loaded_part}"
            )
        except ValueError:
            stability_text = ""
        svg_markup = build_rocket_blueprint_svg(
            geometry,
            view_mode=view_mode,
            selected_component_id=selected_id,
            baseline_geometry=baseline_geometry,
            placement_report=placement_report,
        )

        with ui.row().classes("w-full items-center justify-between flex-wrap gap-2 mb-2"):
            with ui.column().classes("gap-0"):
                ui.label("Blueprint Vetorial 2D — Foguete").classes(
                    "text-base font-semibold text-slate-100"
                )
                ui.label(
                    f"L={geometry.total_length_m:.3f} m · "
                    f"R_max={geometry.max_radius_m * 1000.0:.1f} mm · "
                    f"Referencial nose_to_tail{stability_text}"
                ).classes("text-xs text-slate-400")

            def _on_mode_change(val: object) -> None:
                chosen: BlueprintViewMode = (
                    "external"
                    if val == "external"
                    else ("ghost_diff" if val == "ghost_diff" else "cutaway")
                )
                state.editor_state.set_blueprint_view_mode(chosen)

            ui.toggle(
                BLUEPRINT_VIEW_MODE_OPTIONS,
                value=view_mode,
                on_change=lambda e: _on_mode_change(e.value),
            ).props("dense no-caps color=deep-purple-6 toggle-color=deep-purple-5")

        def _on_svg_click(e: GenericEventArguments) -> None:
            raw_id = e.args if isinstance(e.args, str) else None
            state.editor_state.select_blueprint_component(raw_id)

        svg_host = ui.html(svg_markup, sanitize=False).classes("w-full")
        svg_host.on(
            "click",
            _on_svg_click,
            js_handler=(
                "(e) => { const el = e.target?.closest?.('[data-component-id]'); "
                "emit(el ? el.getAttribute('data-component-id') : null); }"
            ),
        )

        selected_shape = find_selected_blueprint_shape(geometry, selected_id)
        if selected_shape is not None:
            kind_pt = _KIND_LABELS_PT.get(
                selected_shape.component_kind, selected_shape.component_kind
            )
            with ui.row().classes(
                "w-full items-center justify-between flex-wrap gap-2 mt-2 p-3 rounded "
                "bg-violet-950/60 border border-violet-500/60"
            ):
                with ui.column().classes("gap-0"):
                    ui.label(f"Peça selecionada: {selected_shape.label} ({kind_pt})").classes(
                        "text-sm font-semibold text-violet-200"
                    )
                    ui.label(selected_shape.metadata_summary).classes("text-xs text-slate-300")
                ui.button(
                    "Limpar seleção",
                    icon="close",
                    on_click=lambda: state.editor_state.select_blueprint_component(None),
                ).props("flat dense size=sm color=purple-3")
        else:
            ui.label(
                "Clique em qualquer peça no desenho ou na lista abaixo para inspecionar e destacar."
            ).classes("text-xs text-slate-400 mt-2")

    with card:
        render_body()

    def _refresh_blueprint() -> None:
        render_body.refresh()

    unsub = state.subscribe(
        _refresh_blueprint,
        topics={StateTopic.EDITOR, StateTopic.CATALOG},
        is_alive=lambda: not card.is_deleted,
    )
    _attach_client_cleanup(unsub)
    return card


__all__ = [
    "BLUEPRINT_VIEW_MODE_OPTIONS",
    "build_rocket_blueprint_svg",
    "find_selected_blueprint_shape",
    "render_rocket_blueprint",
]
