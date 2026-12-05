"""Look and layout preferences: theme, accent color, text size, row spacing, and which tabs show.

Stored in the settings table under ui.*, applied live to the whole app.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from PySide6.QtGui import QColor, QFont, QPalette
from PySide6.QtWidgets import QApplication, QStyleFactory

from .. import settings

# Every tab the window can show: (key, label). The order here is the default order.
TABS: tuple[tuple[str, str], ...] = (
    ("today", "Today"), ("feed", "Deals"), ("hot", "Hot && cheap"), ("sell", "Sell"), ("cart", "Cart"),
    ("deals", "Promotions"), ("tracker", "Tracker"), ("searches", "Searches"), ("import", "Import"),
    ("settings", "Settings"),
)
SIMPLE_TABS = ("today", "feed", "sell", "tracker", "settings")   # Simple mode keeps just these
REQUIRED_TABS = ("settings",)                                     # can't be hidden, or you'd be locked out
ACCENTS = {"Blue": "#2f6fde", "Green": "#1e8e5a", "Purple": "#7b4fd6", "Orange": "#d9731a", "Red": "#c8393b",
           "Teal": "#13838f", "Pink": "#c2407f", "Graphite": "#5b6470"}
DENSITY_PADDING = {"compact": 1, "comfortable": 4, "spacious": 8}


@dataclass
class Prefs:
    theme: str = "system"            # system, light, dark
    accent: str = "#2f6fde"
    font_pt: int = 10
    density: str = "comfortable"
    tab_order: list[str] = field(default_factory=lambda: [k for k, _ in TABS])
    hidden: list[str] = field(default_factory=list)
    simple_mode: bool = False
    start_tab: str = "today"         # a tab key, or "last"
    last_tab: str = "today"
    show_tips: bool = True           # coach and Today explanations

    def visible_tabs(self) -> list[str]:
        known = [k for k, _ in TABS]
        order = [k for k in self.tab_order if k in known] + [k for k in known if k not in self.tab_order]
        if self.simple_mode:
            return [k for k in order if k in SIMPLE_TABS]
        return [k for k in order if k not in self.hidden or k in REQUIRED_TABS]


def load(conn) -> Prefs:
    p = Prefs()
    p.theme = settings.get(conn, "ui.theme", p.theme) or p.theme
    p.accent = settings.get(conn, "ui.accent", p.accent) or p.accent
    p.font_pt = max(8, min(20, settings.get_int(conn, "ui.font_pt", p.font_pt)))
    p.density = settings.get(conn, "ui.density", p.density) or p.density
    try:
        p.tab_order = json.loads(settings.get(conn, "ui.tab_order", "null") or "null") or p.tab_order
        p.hidden = json.loads(settings.get(conn, "ui.hidden_tabs", "[]") or "[]")
    except ValueError:
        pass
    p.simple_mode = settings.get_int(conn, "ui.simple_mode", 0) == 1
    p.start_tab = settings.get(conn, "ui.start_tab", p.start_tab) or p.start_tab
    p.last_tab = settings.get(conn, "ui.last_tab", p.last_tab) or p.last_tab
    p.show_tips = settings.get_int(conn, "ui.show_tips", 1) == 1
    return p


def save(conn, p: Prefs) -> None:
    for key, value in (("ui.theme", p.theme), ("ui.accent", p.accent), ("ui.font_pt", p.font_pt),
                       ("ui.density", p.density), ("ui.tab_order", json.dumps(p.tab_order)),
                       ("ui.hidden_tabs", json.dumps(p.hidden)), ("ui.simple_mode", int(p.simple_mode)),
                       ("ui.start_tab", p.start_tab), ("ui.show_tips", int(p.show_tips))):
        settings.put(conn, key, value)


def reset(conn) -> Prefs:
    conn.execute("DELETE FROM settings WHERE key IN ('ui.accent', 'ui.tab_order', 'ui.hidden_tabs', 'ui.simple_mode', "
                 "'ui.start_tab', 'ui.show_tips')")
    conn.commit()
    p = Prefs()
    save(conn, p)
    return p


def _system_is_dark(app: QApplication) -> bool:
    try:
        from PySide6.QtCore import Qt

        return app.styleHints().colorScheme() == Qt.ColorScheme.Dark
    except Exception:
        return False


def palette(dark: bool, accent: str) -> QPalette:
    pal = QPalette()
    a = QColor(accent)
    if dark:
        colors = {
            QPalette.ColorRole.Window: "#202124", QPalette.ColorRole.WindowText: "#e8eaed",
            QPalette.ColorRole.Base: "#17181a", QPalette.ColorRole.AlternateBase: "#26272b",
            QPalette.ColorRole.Text: "#e8eaed", QPalette.ColorRole.Button: "#2b2c30",
            QPalette.ColorRole.ButtonText: "#e8eaed", QPalette.ColorRole.ToolTipBase: "#2b2c30",
            QPalette.ColorRole.ToolTipText: "#e8eaed", QPalette.ColorRole.PlaceholderText: "#8a8d93",
            QPalette.ColorRole.Mid: "#3c3d42", QPalette.ColorRole.Dark: "#111214",
        }
        link = a.lighter(140)
    else:
        colors = {
            QPalette.ColorRole.Window: "#f4f5f7", QPalette.ColorRole.WindowText: "#1f2328",
            QPalette.ColorRole.Base: "#ffffff", QPalette.ColorRole.AlternateBase: "#f2f4f7",
            QPalette.ColorRole.Text: "#1f2328", QPalette.ColorRole.Button: "#ffffff",
            QPalette.ColorRole.ButtonText: "#1f2328", QPalette.ColorRole.ToolTipBase: "#ffffff",
            QPalette.ColorRole.ToolTipText: "#1f2328", QPalette.ColorRole.PlaceholderText: "#6e7781",
            QPalette.ColorRole.Mid: "#d0d7de", QPalette.ColorRole.Dark: "#8c959f",
        }
        link = a.darker(110)
    for role, color in colors.items():
        pal.setColor(role, QColor(color))
    pal.setColor(QPalette.ColorRole.Highlight, a)
    pal.setColor(QPalette.ColorRole.HighlightedText, QColor("#ffffff"))
    pal.setColor(QPalette.ColorRole.Link, link)
    pal.setColor(QPalette.ColorRole.BrightText, QColor("#ff5c5c"))
    for role in (QPalette.ColorRole.Text, QPalette.ColorRole.WindowText, QPalette.ColorRole.ButtonText):
        pal.setColor(QPalette.ColorGroup.Disabled, role, QColor("#7d8187"))
    return pal


def is_dark(app: QApplication, p: Prefs) -> bool:
    return p.theme == "dark" or (p.theme == "system" and _system_is_dark(app))


def apply(app: QApplication, p: Prefs) -> None:
    """Apply the preferences to the running app."""
    app.setStyle(QStyleFactory.create("Fusion"))
    dark = is_dark(app, p)
    app.setPalette(palette(dark, p.accent))
    font = QFont(app.font())
    font.setPointSize(p.font_pt)
    app.setFont(font)
    pad = DENSITY_PADDING.get(p.density, 4)
    accent = QColor(p.accent)
    border = "#3c3d42" if dark else "#d0d7de"
    app.setStyleSheet(f"""
        QTableView::item {{ padding: {pad}px 6px; }}
        QPushButton {{ padding: {pad + 2}px 12px; border-radius: 6px; border: 1px solid {border}; }}
        QPushButton:hover {{ border-color: {accent.name()}; }}
        QPushButton[primary="true"] {{ background: {accent.name()}; color: white; border-color: {accent.name()}; }}
        QPushButton[primary="true"]:hover {{ background: {accent.lighter(112).name()}; }}
        QPushButton[primary="true"]:disabled {{ background: transparent; color: #8a8d93; border-color: {border}; }}
        QTabBar::tab {{ padding: {pad + 4}px 14px; }}
        QTabBar::tab:selected {{ border-bottom: 2px solid {accent.name()}; }}
        QGroupBox {{ font-weight: bold; border: 1px solid {border}; border-radius: 8px; margin-top: 12px;
                     padding-top: 8px; }}
        QGroupBox::title {{ subcontrol-origin: margin; left: 10px; padding: 0 4px; }}
        QLineEdit, QPlainTextEdit, QTextEdit, QComboBox, QSpinBox {{ padding: {max(2, pad)}px 6px;
                     border: 1px solid {border}; border-radius: 5px; }}
        QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus {{ border-color: {accent.name()}; }}
        QFrame[card="true"] {{ border: 1px solid {border}; border-radius: 10px; }}
    """)
