"""Look and feel: the Fusion style, one palette, and status colours.

Restrained on purpose - system font, flat surfaces, a single accent - so it
reads as a utility rather than a launcher.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication

ACCENT = "#3b82f6"

LIGHT = {
    "window": "#f6f7f9",
    "base": "#ffffff",
    "alt": "#f1f3f6",
    "text": "#16181d",
    "muted": "#5c6470",
    "border": "#d9dde4",
    "status": {
        "applicable": "#127a3d",
        "applied": "#1f5fa8",
        "update": "#9a6b00",
        "external": "#9a6b00",
        "partial": "#9a6b00",
        "drifted": "#b3261e",
        "deprecated": "#8a8f98",
        "blocked": "#6b4b00",
        "unresolved": "#8a8f98",
        "unavailable": "#8a8f98",
        "invalid": "#b3261e",
    },
}

DARK = {
    "window": "#1b1d22",
    "base": "#22252b",
    "alt": "#282b32",
    "text": "#e6e8ec",
    "muted": "#a2a9b4",
    "border": "#343943",
    "status": {
        "applicable": "#6fcf97",
        "applied": "#7cb0f0",
        "update": "#e0b34e",
        "external": "#e0b34e",
        "partial": "#e0b34e",
        "drifted": "#f0786d",
        "deprecated": "#9aa1ac",
        "blocked": "#e0b34e",
        "unresolved": "#9aa1ac",
        "unavailable": "#9aa1ac",
        "invalid": "#f0786d",
    },
}


def palette_for(dark: bool) -> tuple[QPalette, dict]:
    theme = DARK if dark else LIGHT
    palette = QPalette()
    palette.setColor(QPalette.Window, QColor(theme["window"]))
    palette.setColor(QPalette.WindowText, QColor(theme["text"]))
    palette.setColor(QPalette.Base, QColor(theme["base"]))
    palette.setColor(QPalette.AlternateBase, QColor(theme["alt"]))
    palette.setColor(QPalette.Text, QColor(theme["text"]))
    palette.setColor(QPalette.Button, QColor(theme["window"]))
    palette.setColor(QPalette.ButtonText, QColor(theme["text"]))
    palette.setColor(QPalette.ToolTipBase, QColor(theme["base"]))
    palette.setColor(QPalette.ToolTipText, QColor(theme["text"]))
    palette.setColor(QPalette.Highlight, QColor(ACCENT))
    palette.setColor(QPalette.HighlightedText, QColor("#ffffff"))
    palette.setColor(QPalette.PlaceholderText, QColor(theme["muted"]))
    palette.setColor(QPalette.Disabled, QPalette.Text, QColor(theme["muted"]))
    palette.setColor(QPalette.Disabled, QPalette.ButtonText, QColor(theme["muted"]))
    palette.setColor(QPalette.Disabled, QPalette.WindowText, QColor(theme["muted"]))
    return palette, theme


def apply_theme(app: QApplication, preference: str = "system") -> dict:
    """Returns the theme dict (colours) so views can colour their status text."""
    dark = preference == "dark"
    if preference == "system":
        try:
            dark = app.styleHints().colorScheme() == Qt.ColorScheme.Dark
        except Exception:
            dark = False

    app.setStyle("Fusion")
    palette, theme = palette_for(dark)
    app.setPalette(palette)
    app.setStyleSheet(_stylesheet(theme))
    theme["dark"] = dark
    return theme


def _stylesheet(theme: dict) -> str:
    return f"""
    QMainWindow, QDialog {{ background: {theme['window']}; }}
    QToolBar {{
        border: none;
        border-bottom: 1px solid {theme['border']};
        padding: 6px 10px;
        spacing: 6px;
        background: {theme['window']};
    }}
    QHeaderView::section {{
        background: {theme['alt']};
        color: {theme['muted']};
        border: none;
        border-bottom: 1px solid {theme['border']};
        padding: 7px 8px;
        font-weight: 600;
    }}
    QTableView {{
        border: 1px solid {theme['border']};
        gridline-color: transparent;
        selection-background-color: {ACCENT};
        alternate-background-color: {theme['alt']};
    }}
    QTableView::item {{ padding: 6px 8px; }}
    QLabel#preview {{
        background: {theme['alt']};
        border: 1px solid {theme['border']};
        border-radius: 6px;
        padding: 0;
    }}
    QLineEdit, QComboBox {{
        border: 1px solid {theme['border']};
        border-radius: 6px;
        padding: 5px 8px;
        background: {theme['base']};
        min-width: 120px;
    }}
    QLineEdit:focus, QComboBox:focus {{ border-color: {ACCENT}; }}
    QPushButton {{
        border: 1px solid {theme['border']};
        border-radius: 6px;
        padding: 6px 12px;
        background: {theme['base']};
    }}
    QPushButton:hover {{ border-color: {ACCENT}; }}
    QPushButton:disabled {{ color: {theme['muted']}; background: {theme['window']}; }}
    QPushButton#primary {{
        background: {ACCENT};
        border-color: {ACCENT};
        color: #ffffff;
        font-weight: 600;
    }}
    QPushButton#primary:disabled {{
        background: {theme['alt']};
        border-color: {theme['border']};
        color: {theme['muted']};
    }}
    QTextBrowser {{
        border: 1px solid {theme['border']};
        border-radius: 6px;
        background: {theme['base']};
        padding: 12px;
    }}
    QStatusBar {{ border-top: 1px solid {theme['border']}; }}
    QLabel#muted {{ color: {theme['muted']}; }}
    QLabel#banner {{
        background: {theme['alt']};
        border: 1px solid {theme['border']};
        border-radius: 6px;
        padding: 8px 10px;
    }}
    """
