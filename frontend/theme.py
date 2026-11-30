"""Centralized theme tokens, semantic CSS utilities, and Plotly palette for Hefesto."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Literal

from nicegui import ui

ThemeMode = Literal["light", "dark"]
DEFAULT_THEME_MODE: Final[ThemeMode] = "light"

CLS_PAGE: Final[str] = "hefesto-page"
CLS_CARD: Final[str] = "hefesto-card"
CLS_CARD_MUTED: Final[str] = "hefesto-card-muted"
CLS_EXPANSION: Final[str] = "hefesto-expansion"
CLS_TEXT: Final[str] = "hefesto-text"
CLS_TEXT_MUTED: Final[str] = "hefesto-text-muted"
CLS_BANNER_OK: Final[str] = "hefesto-banner-ok"
CLS_BANNER_WARN: Final[str] = "hefesto-banner-warn"
CLS_BANNER_FAIL: Final[str] = "hefesto-banner-fail"
CLS_BANNER_INFO: Final[str] = "hefesto-banner-info"
CLS_SELECTED: Final[str] = "hefesto-selected"
CLS_SCROLL_LIST: Final[str] = "hefesto-scroll-list"


@dataclass(frozen=True)
class PlotlyTheme:
    """Typed Plotly layout palette synchronized with the active Hefesto ThemeMode."""

    template: str
    paper_bgcolor: str
    plot_bgcolor: str
    font_color: str
    grid_color: str
    annotation_bgcolor: str
    annotation_bordercolor: str
    annotation_font_color: str
    empty_text_color: str


_PLOTLY_THEMES: Final[dict[ThemeMode, PlotlyTheme]] = {
    "light": PlotlyTheme(
        template="plotly_white",
        paper_bgcolor="#ffffff",
        plot_bgcolor="#ffffff",
        font_color="#0f172a",
        grid_color="#e2e8f0",
        annotation_bgcolor="rgba(255,255,255,0.92)",
        annotation_bordercolor="#cbd5e1",
        annotation_font_color="#0f172a",
        empty_text_color="#64748b",
    ),
    "dark": PlotlyTheme(
        template="plotly_dark",
        paper_bgcolor="#0f172a",
        plot_bgcolor="#0f172a",
        font_color="#e2e8f0",
        grid_color="#1e293b",
        annotation_bgcolor="rgba(15,23,42,0.92)",
        annotation_bordercolor="#334155",
        annotation_font_color="#f8fafc",
        empty_text_color="#94a3b8",
    ),
}

_LIGHT_TOKENS: Final[tuple[tuple[str, str], ...]] = (
    ("--hefesto-bg", "#f8fafc"),
    ("--hefesto-surface", "#ffffff"),
    ("--hefesto-surface-muted", "#f8fafc"),
    ("--hefesto-border", "#e2e8f0"),
    ("--hefesto-text", "#0f172a"),
    ("--hefesto-text-muted", "#64748b"),
    ("--hefesto-accent", "#0284c7"),
    ("--hefesto-accent-soft", "#e0f2fe"),
    ("--hefesto-ok-bg", "#ecfdf5"),
    ("--hefesto-ok-border", "#a7f3d0"),
    ("--hefesto-ok-text", "#065f46"),
    ("--hefesto-warn-bg", "#fffbeb"),
    ("--hefesto-warn-border", "#fde68a"),
    ("--hefesto-warn-text", "#78350f"),
    ("--hefesto-fail-bg", "#fff1f2"),
    ("--hefesto-fail-border", "#fecdd3"),
    ("--hefesto-fail-text", "#881337"),
    ("--hefesto-info-bg", "#f0f9ff"),
    ("--hefesto-info-border", "#bae6fd"),
    ("--hefesto-info-text", "#0c4a6e"),
    ("--hefesto-selected-bg", "#f5f3ff"),
    ("--hefesto-selected-border", "#7c3aed"),
    ("--hefesto-canvas-bg", "#020617"),
    ("--hefesto-canvas-surface", "#0f172a"),
    ("--hefesto-canvas-border", "#1e293b"),
    ("--hefesto-canvas-text", "#f1f5f9"),
)

_DARK_TOKENS: Final[tuple[tuple[str, str], ...]] = (
    ("--hefesto-bg", "#0b1120"),
    ("--hefesto-surface", "#111827"),
    ("--hefesto-surface-muted", "#1e293b"),
    ("--hefesto-border", "#334155"),
    ("--hefesto-text", "#f1f5f9"),
    ("--hefesto-text-muted", "#94a3b8"),
    ("--hefesto-accent", "#38bdf8"),
    ("--hefesto-accent-soft", "#082f49"),
    ("--hefesto-ok-bg", "rgba(6, 78, 59, 0.45)"),
    ("--hefesto-ok-border", "#047857"),
    ("--hefesto-ok-text", "#a7f3d0"),
    ("--hefesto-warn-bg", "rgba(120, 53, 15, 0.45)"),
    ("--hefesto-warn-border", "#b45309"),
    ("--hefesto-warn-text", "#fde68a"),
    ("--hefesto-fail-bg", "rgba(136, 19, 55, 0.45)"),
    ("--hefesto-fail-border", "#be123c"),
    ("--hefesto-fail-text", "#fecdd3"),
    ("--hefesto-info-bg", "rgba(12, 74, 110, 0.45)"),
    ("--hefesto-info-border", "#0369a1"),
    ("--hefesto-info-text", "#bae6fd"),
    ("--hefesto-selected-bg", "rgba(76, 29, 149, 0.45)"),
    ("--hefesto-selected-border", "#7c3aed"),
    ("--hefesto-canvas-bg", "#020617"),
    ("--hefesto-canvas-surface", "#0f172a"),
    ("--hefesto-canvas-border", "#1e293b"),
    ("--hefesto-canvas-text", "#f1f5f9"),
)


def _format_css_vars(tokens: tuple[tuple[str, str], ...]) -> str:
    return "\n".join(f"  {name}: {value};" for name, value in tokens)


def get_plotly_theme(mode: ThemeMode = DEFAULT_THEME_MODE) -> PlotlyTheme:
    """Return the Plotly palette for the requested ThemeMode."""
    return _PLOTLY_THEMES[mode]


def build_theme_css(mode: ThemeMode = DEFAULT_THEME_MODE) -> str:
    """Generate semantic CSS custom properties and utility classes for light/dark themes."""
    default_tokens = _DARK_TOKENS if mode == "dark" else _LIGHT_TOKENS
    return (
        ":root {\n"
        f"{_format_css_vars(default_tokens)}\n"
        "}\n"
        '[data-theme="light"] {\n'
        f"{_format_css_vars(_LIGHT_TOKENS)}\n"
        "}\n"
        '[data-theme="dark"] {\n'
        f"{_format_css_vars(_DARK_TOKENS)}\n"
        "}\n"
        "body { background-color: var(--hefesto-bg); color: var(--hefesto-text); }\n"
        ".hefesto-page { background-color: var(--hefesto-bg); color: var(--hefesto-text); }\n"
        ".hefesto-card {\n"
        "  background-color: var(--hefesto-surface) !important;\n"
        "  border: 1px solid var(--hefesto-border);\n"
        "  color: var(--hefesto-text);\n"
        "}\n"
        ".hefesto-card-muted {\n"
        "  background-color: var(--hefesto-surface-muted) !important;\n"
        "  border: 1px solid var(--hefesto-border);\n"
        "  color: var(--hefesto-text);\n"
        "}\n"
        ".hefesto-expansion {\n"
        "  background-color: var(--hefesto-surface);\n"
        "  border: 1px solid var(--hefesto-border);\n"
        "  border-radius: 0.375rem;\n"
        "}\n"
        ".hefesto-text { color: var(--hefesto-text); }\n"
        ".hefesto-text-muted { color: var(--hefesto-text-muted); }\n"
        ".hefesto-banner-ok {\n"
        "  background-color: var(--hefesto-ok-bg) !important;\n"
        "  border: 1px solid var(--hefesto-ok-border) !important;\n"
        "  color: var(--hefesto-ok-text);\n"
        "}\n"
        ".hefesto-banner-warn {\n"
        "  background-color: var(--hefesto-warn-bg) !important;\n"
        "  border: 1px solid var(--hefesto-warn-border) !important;\n"
        "  color: var(--hefesto-warn-text);\n"
        "}\n"
        ".hefesto-banner-fail {\n"
        "  background-color: var(--hefesto-fail-bg) !important;\n"
        "  border: 1px solid var(--hefesto-fail-border) !important;\n"
        "  color: var(--hefesto-fail-text);\n"
        "}\n"
        ".hefesto-banner-info {\n"
        "  background-color: var(--hefesto-info-bg) !important;\n"
        "  border: 1px solid var(--hefesto-info-border) !important;\n"
        "  color: var(--hefesto-info-text);\n"
        "}\n"
        ".hefesto-selected {\n"
        "  background-color: var(--hefesto-selected-bg) !important;\n"
        "  border: 2px solid var(--hefesto-selected-border) !important;\n"
        "}\n"
        ".hefesto-scroll-list {\n"
        "  max-height: 15rem;\n"
        "  overflow-y: auto;\n"
        "}\n"
        ".hefesto-sticky-panel {\n"
        "  background-color: var(--hefesto-bg);\n"
        "}\n"
    )


def install_theme(mode: ThemeMode = DEFAULT_THEME_MODE) -> None:
    """Inject Hefesto semantic CSS tokens and Quasar brand palette into the current page."""
    ui.colors(
        primary="#0284c7",
        secondary="#4f46e5",
        accent="#7c3aed",
        positive="#059669",
        negative="#e11d48",
        info="#0284c7",
        warning="#d97706",
    )
    css = build_theme_css(mode)
    ui.add_head_html(f'<style id="hefesto-theme">\n{css}</style>')


__all__ = [
    "CLS_BANNER_FAIL",
    "CLS_BANNER_INFO",
    "CLS_BANNER_OK",
    "CLS_BANNER_WARN",
    "CLS_CARD",
    "CLS_CARD_MUTED",
    "CLS_EXPANSION",
    "CLS_PAGE",
    "CLS_SCROLL_LIST",
    "CLS_SELECTED",
    "CLS_TEXT",
    "CLS_TEXT_MUTED",
    "DEFAULT_THEME_MODE",
    "PlotlyTheme",
    "ThemeMode",
    "build_theme_css",
    "get_plotly_theme",
    "install_theme",
]
