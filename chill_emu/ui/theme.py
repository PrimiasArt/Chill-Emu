"""Modern Obsidian Dark Gaming Theme stylesheet (QSS) for Chill Emu."""

DARK_GAMING_QSS = """
QMainWindow, QDialog {
    background-color: #090d16;
    color: #e6edf3;
    font-family: 'Segoe UI', sans-serif;
    font-size: 13px;
}

QWidget {
    color: #e6edf3;
    font-family: 'Segoe UI', sans-serif;
}

/* Custom Frameless Top Header Bar */
#TopBar {
    background-color: #0e1422;
    border-bottom: 1px solid #1b263b;
}

#BrandLabel {
    color: #38bdf8;
    font-weight: 800;
    font-size: 13px;
    letter-spacing: 1px;
    padding-left: 2px;
}

#StatusPill {
    background-color: #141d30;
    color: #94a3b8;
    border: 1px solid #24334d;
    border-radius: 11px;
    padding: 2px 10px;
    font-size: 11px;
    font-weight: 600;
}

#StatusPill[state="ready"] {
    background-color: #0b261d;
    color: #34d399;
    border-color: #059669;
}

#StatusPill[state="typing"] {
    background-color: #2b1f0b;
    color: #fbbf24;
    border-color: #d97706;
}

#StatusPill[state="booting"] {
    background-color: #132248;
    color: #60a5fa;
    border-color: #2563eb;
}

#StatusPill[state="sync"] {
    background-color: #25153f;
    color: #c084fc;
    border-color: #9333ea;
}

/* Frameless Window Control Buttons */
QToolButton.WinCtrlBtn {
    background-color: transparent;
    border: none;
    border-radius: 5px;
    padding: 4px;
}
QToolButton.WinCtrlBtn:hover {
    background-color: #1e293b;
}
QToolButton.WinCtrlBtn#WinCloseBtn:hover {
    background-color: #dc2626;
}

/* Right Modern Gaming Sidebar */
#RightSidebar {
    background-color: #0e1422;
    border-left: 1px solid #1b263b;
}

QFrame#SidebarDivider {
    background-color: #1e293b;
    max-height: 1px;
    min-height: 1px;
    margin: 3px 6px;
}

QToolButton.SidebarBtn {
    background-color: transparent;
    color: #cbd5e1;
    border: 1px solid transparent;
    border-radius: 8px;
    padding: 5px;
}

QToolButton.SidebarBtn:hover {
    background-color: #182338;
    border-color: #2c3e5e;
}

QToolButton.SidebarBtn:pressed {
    background-color: #0b1120;
}

QToolButton.SidebarBtn:checked {
    background-color: #132843;
    border-color: #0284c7;
}

QToolButton.TopIconBtn {
    background-color: #151e30;
    border: 1px solid #26354d;
    border-radius: 6px;
    padding: 4px;
}
QToolButton.TopIconBtn:hover {
    background-color: #1e2b42;
    border-color: #38bdf8;
}
QToolButton.TopIconBtn:checked {
    background-color: #132843;
    border-color: #0284c7;
}

/* Standard Buttons */
QPushButton {
    background-color: #162033;
    color: #f1f5f9;
    border: 1px solid #2a3a54;
    border-radius: 7px;
    padding: 5px 12px;
    font-weight: 600;
}

QPushButton:hover {
    background-color: #1f2d47;
    border-color: #425a80;
}

QPushButton:pressed {
    background-color: #0d1424;
}

QPushButton:disabled {
    background-color: #101724;
    color: #475569;
    border-color: #1b2538;
}

QPushButton#PrimaryBtn {
    background-color: #0284c7;
    color: #ffffff;
    border-color: #0369a1;
}

QPushButton#PrimaryBtn:hover {
    background-color: #0ea5e9;
    border-color: #38bdf8;
}

QPushButton#PrimaryBtn:pressed {
    background-color: #0369a1;
}

QPushButton#DangerBtn {
    background-color: #991b1b;
    color: #fee2e2;
    border-color: #b91c1c;
}

QPushButton#DangerBtn:hover {
    background-color: #dc2626;
    border-color: #ef4444;
}

QPushButton#GhostBtn {
    background-color: rgba(22, 32, 51, 160);
    color: #cbd5e1;
    border: 1px solid #26354d;
    border-radius: 7px;
    padding: 6px 12px;
}
QPushButton#GhostBtn:hover {
    background-color: #1e2d47;
    color: #f8fafc;
    border-color: #38bdf8;
}

/* Launchpad Cards & Surface Panels */
QFrame#LaunchCard {
    background-color: #101726;
    border: 1px solid #1e2c45;
    border-radius: 14px;
}

QFrame#SpecChip {
    background-color: #162033;
    border: 1px solid #24344f;
    border-radius: 8px;
}

QFrame#InstanceCard {
    background-color: #121a2b;
    border: 1px solid #1f2e47;
    border-radius: 10px;
}
QFrame#InstanceCard:hover {
    border-color: #38bdf8;
    background-color: #162136;
}
QFrame#InstanceCard[selected="true"] {
    background-color: #142742;
    border: 1px solid #0ea5e9;
}

/* Inputs, Combos, Sliders, Checkboxes */
QComboBox, QLineEdit, QSpinBox {
    background-color: #0d1422;
    color: #f1f5f9;
    border: 1px solid #2a3a54;
    border-radius: 6px;
    padding: 4px 8px;
    selection-background-color: #0284c7;
}

QComboBox:hover, QLineEdit:hover, QSpinBox:hover {
    border-color: #38bdf8;
}

QComboBox::drop-down {
    border: none;
    width: 18px;
}

QComboBox QAbstractItemView {
    background-color: #0f172a;
    color: #f1f5f9;
    border: 1px solid #38bdf8;
    selection-background-color: #0284c7;
    outline: none;
}

QCheckBox {
    spacing: 8px;
    color: #e2e8f0;
}
QCheckBox::indicator {
    width: 16px;
    height: 16px;
    border-radius: 4px;
    border: 1px solid #3b4f6e;
    background-color: #0d1422;
}
QCheckBox::indicator:checked {
    background-color: #0284c7;
    border-color: #38bdf8;
}

QSlider::groove:horizontal {
    height: 5px;
    background: #1e293b;
    border-radius: 3px;
}
QSlider::sub-page:horizontal {
    background: #0ea5e9;
    border-radius: 3px;
}
QSlider::handle:horizontal {
    background: #f8fafc;
    border: 2px solid #0ea5e9;
    width: 14px;
    height: 14px;
    margin: -5px 0;
    border-radius: 7px;
}

/* Tabs, Lists, Scrollbars, Menus */
QTabWidget::pane {
    border: 1px solid #1e293b;
    border-radius: 8px;
    background-color: #0d1422;
    padding: 6px;
}
QTabBar::tab {
    background-color: #111827;
    color: #94a3b8;
    border: 1px solid #1e293b;
    border-bottom: none;
    border-top-left-radius: 7px;
    border-top-right-radius: 7px;
    padding: 7px 16px;
    margin-right: 4px;
    font-weight: 600;
}
QTabBar::tab:selected {
    background-color: #16253d;
    color: #38bdf8;
    border-color: #0284c7;
}

QListWidget, QScrollArea {
    background-color: #0c121e;
    border: 1px solid #1b263b;
    border-radius: 8px;
}

QListWidget::item {
    border-radius: 8px;
    margin: 2px;
}

QScrollBar:vertical {
    background: transparent;
    width: 7px;
    margin: 2px;
}
QScrollBar::handle:vertical {
    background: #2b3c57;
    border-radius: 3px;
    min-height: 24px;
}
QScrollBar::handle:vertical:hover {
    background: #38bdf8;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0px;
}

QGroupBox {
    border: 1px solid #1e2c45;
    border-radius: 10px;
    margin-top: 10px;
    padding: 12px 10px 10px 10px;
    font-weight: 700;
    color: #94a3b8;
    background-color: #0d1422;
}

QGroupBox::title {
    subcontrol-origin: margin;
    left: 12px;
    padding: 0 6px;
}

QMenu {
    background-color: #0f172a;
    color: #f1f5f9;
    border: 1px solid #2b3f5e;
    border-radius: 8px;
    padding: 5px;
}
QMenu::item {
    padding: 6px 18px 6px 12px;
    border-radius: 5px;
}
QMenu::item:selected {
    background-color: #0284c7;
    color: #ffffff;
}
QMenu::separator {
    height: 1px;
    background: #1e293b;
    margin: 4px 6px;
}

QToolTip {
    background-color: #0f172a;
    color: #f8fafc;
    border: 1px solid #38bdf8;
    padding: 5px 9px;
    border-radius: 6px;
    font-size: 12px;
}
"""
