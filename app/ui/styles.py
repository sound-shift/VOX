"""Global Qt stylesheet for VOX."""
from __future__ import annotations

from app.ui.palette import (
    ACCENT_ORANGE,
    BG_DEEP,
    BG_HEADER,
    BG_HOVER,
    BG_PANEL,
    BG_RAISED,
    BG_TRANSPORT,
    BORDER,
    BORDER_LIGHT,
    BRAND_A,
    BRAND_B,
    TEXT_DIM,
    TEXT_PRIMARY,
    TEXT_SECONDARY,
)

from pathlib import Path

_ASSETS = (Path(__file__).resolve().parent / "assets").as_posix()


def _asset(name: str) -> str:
    return f"url({_ASSETS}/{name})"


APP_STYLESHEET = f"""
* {{
    outline: none;
}}
QMainWindow, QDialog {{
    background: {BG_DEEP};
    color: {TEXT_PRIMARY};
}}
QWidget {{
    color: {TEXT_PRIMARY};
}}
QToolTip {{
    background: {BG_HEADER};
    color: {TEXT_PRIMARY};
    border: 1px solid {BORDER_LIGHT};
    border-radius: 6px;
    padding: 6px 8px;
}}
QMenuBar {{
    background: {BG_DEEP};
    color: {TEXT_SECONDARY};
    padding: 2px 6px;
}}
QMenuBar::item {{
    padding: 5px 10px;
    border-radius: 6px;
}}
QMenuBar::item:selected {{
    background: {BG_RAISED};
    color: {TEXT_PRIMARY};
}}
QMenu {{
    background: {BG_PANEL};
    color: {TEXT_PRIMARY};
    border: 1px solid {BORDER_LIGHT};
    border-radius: 10px;
    padding: 6px;
}}
QMenu::item {{
    /* the left padding always leaves room for a check mark, so every menu lines up the same */
    padding: 7px 30px 7px 32px;
    border-radius: 6px;
    background: transparent;
}}
QMenu[checks="true"]::item {{
    padding-left: 18px;
}}
QMenu::item:selected {{
    background: {ACCENT_ORANGE};
    color: #140904;
}}
QMenu::item:disabled {{
    color: {TEXT_DIM};
    background: transparent;
}}
QMenu::indicator {{
    width: 14px;
    height: 14px;
    left: 10px;
}}
QMenu::indicator:checked {{
    image: {_asset("check.svg")};
}}
QMenu::indicator:checked:selected {{
    image: {_asset("check_white.svg")};
}}
QMenu::icon {{
    left: 10px;
}}
QMenu::right-arrow {{
    image: {_asset("chevron_right.svg")};
    width: 10px;
    height: 10px;
    right: 10px;
}}
QMenu::separator {{
    height: 1px;
    background: {BORDER};
    margin: 5px 8px;
}}
QStatusBar {{
    background: {BG_TRANSPORT};
    color: {TEXT_DIM};
    border-top: 1px solid {BORDER};
}}
QStatusBar QLabel {{
    color: {TEXT_DIM};
}}
QScrollBar:vertical {{
    background: transparent;
    width: 10px;
    margin: 2px;
}}
QScrollBar::handle:vertical {{
    background: {BORDER_LIGHT};
    border-radius: 3px;
    min-height: 28px;
}}
QScrollBar:horizontal {{
    background: transparent;
    height: 10px;
    margin: 2px;
}}
QScrollBar::handle:horizontal {{
    background: {BORDER_LIGHT};
    border-radius: 3px;
    min-width: 28px;
}}
QScrollBar::handle:hover {{
    background: #4a5366;
}}
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{
    background: none;
    width: 0; height: 0;
}}
QComboBox, QLineEdit, QSpinBox, QDoubleSpinBox, QPlainTextEdit {{
    background: {BG_RAISED};
    color: {TEXT_PRIMARY};
    border: 1px solid {BORDER};
    border-radius: 8px;
    padding: 6px 10px;
    min-height: 20px;
    selection-background-color: {ACCENT_ORANGE};
}}
QComboBox:hover, QLineEdit:hover, QSpinBox:hover, QDoubleSpinBox:hover {{
    border-color: {BORDER_LIGHT};
}}
QComboBox:focus, QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QPlainTextEdit:focus {{
    border-color: {ACCENT_ORANGE};
}}
QComboBox {{
    combobox-popup: 0;
    padding-right: 28px;
}}
QComboBox::drop-down {{
    subcontrol-origin: padding;
    subcontrol-position: center right;
    border: none;
    width: 26px;
}}
QComboBox::down-arrow {{
    image: {_asset("chevron_down.svg")};
    width: 11px;
    height: 11px;
}}
QComboBox::down-arrow:disabled, QSpinBox::up-arrow:disabled, QSpinBox::down-arrow:disabled {{
    image: none;
}}
QComboBoxPrivateContainer {{
    background: transparent;
    border: none;
}}
QComboBox QAbstractItemView {{
    background: {BG_PANEL};
    color: {TEXT_PRIMARY};
    border: 1px solid {BORDER_LIGHT};
    border-radius: 8px;
    padding: 4px;
    outline: none;
    selection-background-color: {BG_HOVER};
    selection-color: {TEXT_PRIMARY};
}}
QComboBox QAbstractItemView::item {{
    min-height: 26px;
    padding: 0 10px;
    border-radius: 6px;
}}
QComboBox QAbstractItemView::item:selected, QComboBox QAbstractItemView::item:hover {{
    background: {ACCENT_ORANGE};
    color: #140904;
}}
QSpinBox, QDoubleSpinBox {{
    padding-right: 24px;
}}
QSpinBox::up-button, QDoubleSpinBox::up-button, QSpinBox::down-button, QDoubleSpinBox::down-button {{
    subcontrol-origin: border;
    width: 22px;
    border: none;
    background: transparent;
}}
QSpinBox::up-button, QDoubleSpinBox::up-button {{
    subcontrol-position: top right;
    margin-top: 3px;
}}
QSpinBox::down-button, QDoubleSpinBox::down-button {{
    subcontrol-position: bottom right;
    margin-bottom: 3px;
}}
QSpinBox::up-button:hover, QDoubleSpinBox::up-button:hover, QSpinBox::down-button:hover, QDoubleSpinBox::down-button:hover {{
    background: {BG_HOVER};
    border-radius: 4px;
}}
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {{
    image: {_asset("chevron_up.svg")};
    width: 9px;
    height: 9px;
}}
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {{
    image: {_asset("chevron_down.svg")};
    width: 9px;
    height: 9px;
}}
QCheckBox::indicator:checked {{
    image: {_asset("check_white.svg")};
}}
QPushButton, QToolButton {{
    background: {BG_RAISED};
    color: {TEXT_PRIMARY};
    border: 1px solid {BORDER};
    border-radius: 8px;
    padding: 7px 14px;
    font-weight: 600;
}}
QPushButton:hover, QToolButton:hover {{
    background: {BG_HOVER};
    border-color: {BORDER_LIGHT};
}}
QPushButton:pressed, QToolButton:pressed {{
    background: {BG_HEADER};
}}
QPushButton:checked, QToolButton:checked {{
    background: rgba(255, 107, 61, 0.16);
    color: {BRAND_A};
    border-color: {ACCENT_ORANGE};
}}
QPushButton:disabled, QToolButton:disabled {{
    color: {TEXT_DIM};
    background: {BG_PANEL};
    border-color: {BORDER};
}}
QPushButton#primaryBtn {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 {BRAND_A}, stop:1 {BRAND_B});
    color: #ffffff;
    border: none;
    padding: 9px 18px;
}}
QPushButton#primaryBtn:hover {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #ff9b63, stop:1 #ea5a3c);
}}
QPushButton#ghostBtn {{
    background: transparent;
    border: 1px solid transparent;
    color: {TEXT_SECONDARY};
}}
QPushButton#ghostBtn:hover {{
    background: {BG_RAISED};
    color: {TEXT_PRIMARY};
}}
QPushButton#segLeft, QPushButton#segRight {{
    border-radius: 0px;
    padding: 6px 10px;
}}
QPushButton#segLeft {{
    border-top-left-radius: 8px;
    border-bottom-left-radius: 8px;
}}
QPushButton#segRight {{
    border-top-right-radius: 8px;
    border-bottom-right-radius: 8px;
}}
QGroupBox {{
    background: {BG_PANEL};
    color: {TEXT_SECONDARY};
    border: 1px solid {BORDER};
    border-radius: 12px;
    margin-top: 14px;
    padding: 14px 10px 10px 10px;
    font-weight: 700;
}}
QGroupBox::title {{
    subcontrol-origin: margin;
    left: 12px;
    padding: 0 6px;
    color: {TEXT_SECONDARY};
}}
QLabel#sectionTitle {{
    color: {TEXT_DIM};
    font-size: 10px;
    font-weight: 800;
    letter-spacing: 1.5px;
}}
QLabel#hint {{
    color: {TEXT_DIM};
    font-size: 10px;
}}
QCheckBox, QRadioButton {{
    spacing: 8px;
    color: {TEXT_SECONDARY};
}}
QCheckBox::indicator, QRadioButton::indicator {{
    width: 16px; height: 16px;
}}
QCheckBox::indicator {{
    border: 1px solid {BORDER_LIGHT};
    border-radius: 4px;
    background: {BG_RAISED};
}}
QCheckBox::indicator:checked {{
    background: {ACCENT_ORANGE};
    border-color: {ACCENT_ORANGE};
}}
QRadioButton::indicator {{
    border: 1px solid {BORDER_LIGHT};
    border-radius: 8px;
    background: {BG_RAISED};
}}
QRadioButton::indicator:checked {{
    background: qradialgradient(cx:0.5, cy:0.5, radius:0.5, fx:0.5, fy:0.5, stop:0 {ACCENT_ORANGE}, stop:0.45 {ACCENT_ORANGE}, stop:0.55 {BG_RAISED}, stop:1 {BG_RAISED});
    border-color: {ACCENT_ORANGE};
}}
QSlider::groove:horizontal {{
    height: 4px;
    background: {BORDER_LIGHT};
    border-radius: 2px;
}}
QSlider::sub-page:horizontal {{
    background: {ACCENT_ORANGE};
    border-radius: 2px;
}}
QSlider::handle:horizontal {{
    background: {TEXT_PRIMARY};
    width: 14px; height: 14px;
    margin: -5px 0;
    border-radius: 7px;
}}
QListWidget {{
    background: {BG_DEEP};
    border: 1px solid {BORDER};
    border-radius: 10px;
    padding: 4px;
}}
QListWidget::item {{
    padding: 6px 8px;
    border-radius: 6px;
}}
QListWidget::item:hover {{
    background: {BG_RAISED};
}}
QListWidget::item:selected {{
    background: {BG_HOVER};
    color: {TEXT_PRIMARY};
}}
QTabWidget::pane {{
    border: none;
}}
QTabBar::tab {{
    background: transparent;
    color: {TEXT_DIM};
    padding: 8px 12px;
    margin: 0 2px;
    border-bottom: 2px solid transparent;
    font-weight: 700;
}}
QTabBar::tab:hover {{
    color: {TEXT_SECONDARY};
}}
QTabBar::tab:selected {{
    color: {TEXT_PRIMARY};
    border-bottom: 2px solid {ACCENT_ORANGE};
}}
QProgressBar {{
    background: {BG_RAISED};
    border: none;
    border-radius: 5px;
    height: 10px;
    text-align: center;
    color: {TEXT_SECONDARY};
}}
QProgressBar::chunk {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {BRAND_A}, stop:1 {BRAND_B});
    border-radius: 5px;
}}
QScrollArea {{
    background: transparent;
    border: none;
}}
"""
