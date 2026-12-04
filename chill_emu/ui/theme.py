"""Dark Gaming Theme stylesheet (QSS) for Chill Emu."""

DARK_GAMING_QSS = """
QMainWindow, QDialog {
    background-color: #0b0f17;
    color: #e6edf3;
    font-family: 'Segoe UI', sans-serif;
    font-size: 13px;
}

QWidget {
    color: #e6edf3;
    font-family: 'Segoe UI', sans-serif;
}

/* Top Header Bar */
#TopBar {
    background-color: #111724;
    border-bottom: 1px solid #1e293b;
}

#BrandLabel {
    color: #38bdf8;
    font-weight: 800;
    font-size: 14px;
    letter-spacing: 1px;
    padding-left: 6px;
}

#StatusPill {
    background-color: #172033;
    color: #94a3b8;
    border: 1px solid #26344d;
    border-radius: 11px;
    padding: 3px 10px;
    font-size: 12px;
    font-weight: 600;
}

#StatusPill[state="ready"] {
    background-color: #0d281e;
    color: #34d399;
    border-color: #059669;
}

#StatusPill[state="typing"] {
    background-color: #2e210b;
    color: #fbbf24;
    border-color: #d97706;
}

#StatusPill[state="booting"] {
    background-color: #172554;
    color: #60a5fa;
    border-color: #2563eb;
}

/* Right BlueStacks Sidebar */
#RightSidebar {
    background-color: #111724;
    border-left: 1px solid #1e293b;
}

QToolButton.SidebarBtn {
    background-color: transparent;
    color: #cbd5e1;
    border: 1px solid transparent;
    border-radius: 7px;
    font-size: 16px;
    padding: 6px;
}

QToolButton.SidebarBtn:hover {
    background-color: #1e293b;
    color: #38bdf8;
    border-color: #334155;
}

QToolButton.SidebarBtn:pressed {
    background-color: #0f172a;
}

QToolButton.SidebarBtn:checked {
    background-color: #162a45;
    color: #38bdf8;
    border-color: #0284c7;
}

/* Buttons */
QPushButton {
    background-color: #1e293b;
    color: #f1f5f9;
    border: 1px solid #334155;
    border-radius: 6px;
    padding: 5px 12px;
    font-weight: 600;
}

QPushButton:hover {
    background-color: #29384e;
    border-color: #475569;
}

QPushButton:pressed {
    background-color: #0f172a;
}

QPushButton:disabled {
    background-color: #131a26;
    color: #475569;
    border-color: #1e293b;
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

QPushButton#DangerBtn {
    background-color: #991b1b;
    color: #fee2e2;
    border-color: #b91c1c;
}

QPushButton#DangerBtn:hover {
    background-color: #dc2626;
}

/* Inputs & Combos */
QComboBox, QLineEdit, QSpinBox {
    background-color: #0f172a;
    color: #f1f5f9;
    border: 1px solid #334155;
    border-radius: 6px;
    padding: 4px 8px;
    selection-background-color: #0284c7;
}

QComboBox:hover, QLineEdit:hover, QSpinBox:hover {
    border-color: #38bdf8;
}

QComboBox::drop-down {
    border: none;
    width: 20px;
}

QListWidget {
    background-color: #0f172a;
    border: 1px solid #1e293b;
    border-radius: 8px;
    padding: 4px;
}

QListWidget::item {
    padding: 8px 10px;
    border-radius: 6px;
    margin-bottom: 2px;
}

QListWidget::item:selected {
    background-color: #162a45;
    color: #38bdf8;
    border: 1px solid #0284c7;
}

QGroupBox {
    border: 1px solid #1e293b;
    border-radius: 8px;
    margin-top: 10px;
    padding-top: 10px;
    font-weight: 700;
    color: #94a3b8;
}

QGroupBox::title {
    subcontrol-origin: margin;
    left: 10px;
    padding: 0 5px;
}

QToolTip {
    background-color: #0f172a;
    color: #f8fafc;
    border: 1px solid #38bdf8;
    padding: 5px 8px;
    border-radius: 5px;
}
"""
