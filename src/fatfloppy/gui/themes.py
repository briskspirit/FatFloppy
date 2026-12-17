"""Use paired text and surface colors for native and fallback Qt palettes."""


def _theme(*, panel, surface, text, muted, border, accent, hover):
    return f"""
    QMainWindow, QMenuBar, QMenu, QToolBar, QStatusBar, QDockWidget,
    QGroupBox, QScrollArea, QScrollArea > QWidget > QWidget {{
        background-color: {panel};
        color: {text};
    }}
    QMainWindow::separator {{
        background: {border};
        width: 4px;
        height: 4px;
    }}
    QMainWindow::separator:hover {{ background: {accent}; }}
    QMenuBar, QMenu, QToolBar {{ padding: 3px; spacing: 3px; }}
    QDockWidget::title {{
        padding: 5px;
        color: {text};
        background: {panel};
    }}
    QToolButton {{
        background: transparent;
        color: {text};
        padding: 5px;
        border: none;
        border-radius: 4px;
    }}
    QToolButton:disabled, QMenu::item:disabled {{ color: {muted}; }}
    QToolButton:hover, QMenu::item:selected, QMenuBar::item:selected {{
        background: {hover};
        color: {text};
    }}
    QToolBar#MediaToolbar, QToolBar#MediaToolbar QLabel {{
        background: {surface};
        color: {text};
        font-weight: 600;
    }}
    QToolBar#MediaToolbar QToolButton:enabled {{ color: {accent}; }}
    QTreeWidget, QPlainTextEdit, QTableView, QGraphicsView {{
        background: {surface};
        color: {text};
        border: none;
        selection-background-color: #2469a8;
        selection-color: #ffffff;
    }}
    QTreeWidget::item {{ padding: 3px; }}
    QGroupBox QLabel, QStatusBar QLabel {{ color: {text}; background: transparent; }}
    QHeaderView::section {{
        color: {muted};
        background: {surface};
        padding: 4px;
        border: none;
        border-bottom: 1px solid {border};
    }}
    """


def get_dark_theme() -> str:
    return _theme(
        panel="#242930",
        surface="#191e24",
        text="#ecf1f7",
        muted="#b3bfcd",
        border="#3b4651",
        accent="#94cfff",
        hover="#354250",
    )


def get_light_theme() -> str:
    return _theme(
        panel="#eff2f6",
        surface="#ffffff",
        text="#1d2733",
        muted="#526175",
        border="#d4dbe4",
        accent="#145c9b",
        hover="#d9e6f4",
    )
