"""Цветовые токены и оформление приложения."""
from __future__ import annotations

import re
import sys

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QPalette
from PySide6.QtWidgets import QApplication

from .resources import asset_url

# QSS требует прямые слеши в url() даже на Windows; кавычки обязательны, иначе
# путь со спецсимволами (например «&» в имени папки) ломает разбор правила.
_CHECK_ICON = asset_url("check.svg")
_CHEVRON_UP = asset_url("chevron-up.svg")
_CHEVRON_DOWN = asset_url("chevron-down.svg")


class Palette:
    PRIMARY = "#2563eb"
    PRIMARY_HOVER = "#1d4ed8"
    PRIMARY_PRESSED = "#1e40af"
    PRIMARY_SOFT = "#eff6ff"

    SUCCESS = "#16a34a"
    SUCCESS_SOFT = "#f0fdf4"
    WARNING = "#d97706"
    WARNING_SOFT = "#fffbeb"
    DANGER = "#dc2626"
    DANGER_SOFT = "#fef2f2"
    INFO = "#0891b2"
    INFO_SOFT = "#ecfeff"

    BG = "#f5f7fa"
    SURFACE = "#ffffff"
    SURFACE_ALT = "#fafbfc"
    BORDER = "#e2e8f0"
    BORDER_STRONG = "#cbd5e1"

    TEXT = "#0f172a"
    TEXT_MUTED = "#64748b"
    TEXT_FAINT = "#94a3b8"
    TEXT_ON_PRIMARY = "#ffffff"

    SELECTION = "#dbeafe"
    HIGHLIGHT = "#fde68a"


_LIGHT_COLORS = {name: color for name, color in vars(Palette).items() if name.isupper()}
_DARK_COLORS = {
    **_LIGHT_COLORS,
    "BG": "#131b28",
    "SURFACE": "#1c2737",
    "SURFACE_ALT": "#243246",
    "BORDER": "#34455c",
    "BORDER_STRONG": "#52647c",
    "TEXT": "#ebf0f8",
    "TEXT_MUTED": "#aebbd0",
    "TEXT_FAINT": "#899ab2",
    "PRIMARY": "#86b4ff",
    "PRIMARY_HOVER": "#4779cd",
    "PRIMARY_PRESSED": "#2e569d",
    "PRIMARY_SOFT": "#243d61",
    "SUCCESS": "#65d6a0",
    "SUCCESS_SOFT": "#203b33",
    "WARNING": "#f6be69",
    "WARNING_SOFT": "#433425",
    "DANGER": "#ff9298",
    "DANGER_SOFT": "#472c36",
    "INFO": "#77d4e7",
    "INFO_SOFT": "#213e4b",
    "SELECTION": "#2b466e",
    "HIGHLIGHT": "#57431e",
}
_QSS_COLOR = re.compile(r"(?P<foreground>(?<![\w-])color:\s*)?(?P<hex>#[0-9a-f]{6})\b", re.I)


def dark_mode_enabled() -> bool:
    return Palette.BG == _DARK_COLORS["BG"]


def themed_color(color: str) -> str:
    """Разрешает цвет из словаря, созданного до чтения пользовательской темы."""
    return _DARK_ACCENTS.get(color, color) if dark_mode_enabled() else color


_DARK_ACCENTS = {
    _LIGHT_COLORS[name]: _DARK_COLORS[name]
    for name in ("PRIMARY", "SUCCESS", "WARNING", "DANGER", "INFO", "TEXT_MUTED", "TEXT_FAINT")
}


def apply_theme(app: QApplication, dark: bool) -> None:
    """Обновляет палитру Qt и локальные стили уже открытых страниц."""
    previous = _DARK_COLORS if dark_mode_enabled() else _LIGHT_COLORS
    colors = _DARK_COLORS if dark else _LIGHT_COLORS
    replacements = {old: colors[name] for name, old in previous.items() if old != colors[name]}

    def replace_color(match: re.Match[str]) -> str:
        value = match["hex"]
        foreground = match["foreground"] or ""
        # Белый текст у залитых кнопок и пометок одинаков в обеих темах.
        if foreground and value.lower() == _LIGHT_COLORS["TEXT_ON_PRIMARY"]:
            return match[0]
        return foreground + replacements.get(value.lower(), value)

    for name, color in colors.items():
        setattr(Palette, name, color)
    app.styleHints().setColorScheme(Qt.ColorScheme.Dark if dark else Qt.ColorScheme.Light)
    app.setPalette(_qt_palette(colors, dark))
    app.setStyleSheet(_stylesheet())
    if replacements:
        for widget in app.allWidgets():
            old_style = widget.styleSheet()
            new_style = _QSS_COLOR.sub(replace_color, old_style)
            if old_style != new_style:
                widget.setStyleSheet(new_style)


class Metrics:
    RADIUS = 10
    RADIUS_SM = 6
    RADIUS_LG = 14
    GAP = 12
    PAD = 16
    ROW_HEIGHT = 34
    SIDEBAR_WIDTH = 212
    SIDEBAR_COLLAPSED_WIDTH = 64
    NAV_ICON_SIZE = 24


STATUS_COLORS: dict[str, tuple[str, str]] = {
    "matched": (Palette.SUCCESS, Palette.SUCCESS_SOFT),
    "review": (Palette.WARNING, Palette.WARNING_SOFT),
    "ambiguous": (Palette.INFO, Palette.INFO_SOFT),
    "manual": (Palette.PRIMARY, Palette.PRIMARY_SOFT),
    "not_found": (Palette.DANGER, Palette.DANGER_SOFT),
}


def score_color(score: float) -> QColor:
    """Цвет индикатора Match Score: от красного к зелёному."""
    if score >= 90:
        return QColor(Palette.SUCCESS)
    if score >= 75:
        return QColor("#65a30d")
    if score >= 55:
        return QColor(Palette.WARNING)
    return QColor(Palette.DANGER)


# Шрифты своей системы. Segoe на macOS нет, и Qt на каждое отсутствующее имя
# перебирает все установленные семейства в поисках замены — старт медленнее,
# а подобранная замена не всегда та, что нужна.
if sys.platform == "darwin":
    UI_FONT = ".AppleSystemUIFont"
    _UI_FONTS = '".AppleSystemUIFont", "Helvetica Neue", sans-serif'
    _MONO_FONTS = 'Menlo, Monaco, monospace'
else:
    UI_FONT = "Segoe UI"
    _UI_FONTS = '"Segoe UI Variable Text", "Segoe UI", "Inter", sans-serif'
    _MONO_FONTS = '"Cascadia Mono", Consolas, monospace'


def small_font() -> QFont:
    """Шрифт подписей графиков."""
    return QFont(UI_FONT, 8)


def light_palette() -> QPalette:
    return _qt_palette(_LIGHT_COLORS, False)


def _qt_palette(colors: dict[str, str], dark: bool) -> QPalette:
    palette = QPalette()
    roles: dict[QPalette.ColorRole, str] = {
        QPalette.ColorRole.Window: "BG",
        QPalette.ColorRole.WindowText: "TEXT",
        QPalette.ColorRole.Base: "SURFACE",
        QPalette.ColorRole.AlternateBase: "SURFACE_ALT",
        QPalette.ColorRole.Text: "TEXT",
        QPalette.ColorRole.PlaceholderText: "TEXT_FAINT",
        QPalette.ColorRole.Button: "SURFACE",
        QPalette.ColorRole.ButtonText: "TEXT",
        QPalette.ColorRole.BrightText: "TEXT_ON_PRIMARY",
        QPalette.ColorRole.ToolTipBase: "SURFACE_ALT" if dark else "TEXT",
        QPalette.ColorRole.ToolTipText: "TEXT" if dark else "SURFACE",
        QPalette.ColorRole.Highlight: "SELECTION",
        QPalette.ColorRole.HighlightedText: "TEXT",
        QPalette.ColorRole.Link: "PRIMARY",
        QPalette.ColorRole.Light: "SURFACE",
        QPalette.ColorRole.Midlight: "SURFACE_ALT",
        QPalette.ColorRole.Mid: "BORDER_STRONG",
        QPalette.ColorRole.Dark: "TEXT_FAINT",
        QPalette.ColorRole.Shadow: "TEXT_MUTED",
    }
    for role, color in roles.items():
        palette.setColor(role, QColor(colors[color]))
    for role in (QPalette.ColorRole.WindowText, QPalette.ColorRole.Text,
                 QPalette.ColorRole.ButtonText):
        palette.setColor(QPalette.ColorGroup.Disabled, role, QColor(colors["TEXT_FAINT"]))
    return palette


def _stylesheet() -> str:
    dark = dark_mode_enabled()
    primary_fill = "#3268c1" if dark else Palette.PRIMARY
    success_fill = "#267651" if dark else Palette.SUCCESS
    tooltip_fill = Palette.SURFACE_ALT if dark else Palette.TEXT
    tooltip_text = Palette.TEXT if dark else Palette.SURFACE
    return f"""
* {{
    font-family: {_UI_FONTS};
    font-size: 13px;
    color: {Palette.TEXT};
}}

QWidget#Root, QMainWindow {{ background: {Palette.BG}; }}

QLabel#PageTitle {{ font-size: 22px; font-weight: 600; }}
QLabel#PageSubtitle {{ font-size: 13px; color: {Palette.TEXT_MUTED}; }}
QLabel#SectionTitle {{ font-size: 15px; font-weight: 600; }}
QLabel#Hint {{ color: {Palette.TEXT_MUTED}; font-size: 12px; }}
QLabel#Metric {{ font-size: 24px; font-weight: 600; }}
QLabel#MetricLabel {{ font-size: 12px; color: {Palette.TEXT_MUTED}; }}

QFrame#Card, QWidget#Card {{
    background: {Palette.SURFACE};
    border: 1px solid {Palette.BORDER};
    border-radius: {Metrics.RADIUS}px;
}}
/* Подложка под превью этикетки: серый «стол», на котором лежит белый лист. */
QFrame#LabelStage {{
    background: {Palette.BG};
    border: 1px solid {Palette.BORDER};
    border-radius: {Metrics.RADIUS}px;
}}
QLabel#LabelSheet {{
    background: {Palette.SURFACE};
    border: 1px solid {Palette.BORDER_STRONG};
}}
QLabel#FormSection {{ font-size: 13px; font-weight: 600; }}
QLabel#FormCaption {{ color: {Palette.TEXT_MUTED}; font-size: 12px; }}
QFrame#Divider {{ background: {Palette.BORDER}; max-height: 1px; border: none; }}

QWidget#Sidebar {{
    background: {Palette.SURFACE};
    border-right: 1px solid {Palette.BORDER};
}}
QLabel#Brand {{ font-size: 16px; font-weight: 700; }}
QLabel#BrandSub {{ font-size: 11px; color: {Palette.TEXT_FAINT}; }}

/* Кнопка выгрузки локальной базы — рядом с переключателем BaseToggle,
   видна только пока база локальная (см. BaseToggle в widgets/base_toggle.py). */
QToolButton#BaseUploadButton {{
    background: {Palette.SURFACE_ALT};
    border: 1px solid {Palette.BORDER};
    border-radius: {Metrics.RADIUS_SM}px;
    padding: 5px;
}}
QToolButton#BaseUploadButton:hover {{
    border-color: {Palette.WARNING};
    background: {Palette.WARNING_SOFT};
}}

QPushButton#NavButton {{
    background: transparent;
    border: none;
    border-radius: {Metrics.RADIUS_SM}px;
    padding: 6px 8px;
    text-align: left;
    font-size: 13px;
    font-weight: 500;
    color: {Palette.TEXT_MUTED};
}}
QPushButton#NavButton:hover {{ background: {Palette.SURFACE_ALT}; color: {Palette.TEXT}; }}
QPushButton#NavButton:checked {{
    background: {Palette.PRIMARY_SOFT};
    color: {Palette.PRIMARY};
    font-weight: 600;
}}

/* Свёрнутое меню: подписей нет, иконка стоит по центру кнопки. */
QWidget#Sidebar[collapsed="true"] QPushButton#NavButton {{
    padding: 6px 0;
    text-align: center;
}}

QLabel#MarkingEmblem {{
    background: {Palette.PRIMARY_SOFT};
    border-radius: {Metrics.RADIUS}px;
}}
QPushButton#MarkingTool {{
    min-height: 28px;
    padding: 6px 10px;
    text-align: left;
    background: {Palette.SURFACE};
    border: 1px solid {Palette.BORDER};
    border-radius: {Metrics.RADIUS}px;
}}
QPushButton#MarkingTool:hover {{
    background: {Palette.SURFACE_ALT};
    border-color: {Palette.BORDER_STRONG};
}}
QPushButton#MarkingTool:checked {{
    background: {Palette.PRIMARY_SOFT};
    border-color: {Palette.PRIMARY};
    font-weight: 600;
}}
QPushButton#MarkingTool:focus {{ border-color: {Palette.PRIMARY}; }}
QTabWidget#MarkingContent::pane {{ border: none; }}
QPlainTextEdit#MarkingText, QLineEdit#MarkingScan {{
    background: {Palette.SURFACE_ALT};
    border: 1px solid {Palette.BORDER_STRONG};
    border-radius: {Metrics.RADIUS}px;
    padding: 8px;
    selection-background-color: {Palette.SELECTION};
}}
QPlainTextEdit#MarkingText:focus, QLineEdit#MarkingScan:focus {{
    background: {Palette.SURFACE};
    border-color: {Palette.PRIMARY};
}}
QFrame#MarkingMetric {{
    background: {Palette.SURFACE_ALT};
    border-radius: {Metrics.RADIUS}px;
}}

QToolButton#SidebarToggle {{
    background: transparent;
    border: none;
    border-radius: {Metrics.RADIUS_SM}px;
    padding: 6px;
}}
QToolButton#SidebarToggle:hover {{ background: {Palette.SURFACE_ALT}; }}
/* Метка «локальная база» в свёрнутом меню — переключателя там не видно, а
   перепутать базы дорого. */
QLabel#BaseBadge {{
    background: {Palette.WARNING_SOFT};
    color: {Palette.WARNING};
    border-radius: {Metrics.RADIUS_SM}px;
    padding: 3px 0;
    font-size: 10px;
    font-weight: 700;
}}

QPushButton {{
    background: {Palette.SURFACE};
    border: 1px solid {Palette.BORDER_STRONG};
    border-radius: {Metrics.RADIUS_SM}px;
    padding: 7px 14px;
    font-weight: 500;
}}
/* Указатель меню не рисуем: тема не задаёт ему картинку, и системная стрелка
   наезжает на подпись. Кнопки с меню помечают себя знаком в тексте. */
QPushButton::menu-indicator {{ image: none; width: 0; }}
QPushButton:hover {{ background: {Palette.SURFACE_ALT}; border-color: {Palette.TEXT_FAINT}; }}
QPushButton:pressed {{ background: {Palette.BORDER}; }}
QPushButton:disabled {{ color: {Palette.TEXT_FAINT}; background: {Palette.SURFACE_ALT}; }}

QPushButton#Primary {{
    background: {primary_fill};
    border: 1px solid {primary_fill};
    color: {Palette.TEXT_ON_PRIMARY};
    font-weight: 600;
}}
QPushButton#Primary:hover {{ background: {Palette.PRIMARY_HOVER}; border-color: {Palette.PRIMARY_HOVER}; }}
QPushButton#Primary:pressed {{ background: {Palette.PRIMARY_PRESSED}; }}
QPushButton#Primary:disabled {{ background: {Palette.BORDER}; border-color: {Palette.BORDER}; color: {Palette.TEXT_FAINT}; }}

QPushButton#Success {{
    background: {success_fill}; border-color: {success_fill};
    color: {Palette.TEXT_ON_PRIMARY}; font-weight: 600;
}}
QPushButton#Success:hover {{ background: #15803d; border-color: #15803d; }}
QPushButton#Success:disabled {{ background: {Palette.BORDER}; border-color: {Palette.BORDER}; color: {Palette.TEXT_FAINT}; }}

QPushButton#Danger {{ color: {Palette.DANGER}; border-color: {Palette.DANGER_SOFT}; }}
QPushButton#Danger:hover {{ background: {Palette.DANGER_SOFT}; }}

QPushButton#Ghost {{ background: transparent; border: none; padding: 6px 8px; color: {Palette.TEXT_MUTED}; }}
QPushButton#Ghost:hover {{ background: {Palette.SURFACE_ALT}; color: {Palette.TEXT}; }}

QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QDateEdit {{
    background: {Palette.SURFACE};
    border: 1px solid {Palette.BORDER_STRONG};
    border-radius: {Metrics.RADIUS_SM}px;
    padding: 7px 10px;
    selection-background-color: {Palette.SELECTION};
    selection-color: {Palette.TEXT};
}}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus,
QDateEdit:focus {{
    border-color: {Palette.PRIMARY};
}}
/* Заблокированное поле должно читаться как заблокированное. Правило было
   только для QLineEdit, из-за чего в карточке чужой оплаты список, сумма и
   комментарий выглядели обычными, хотя не принимали ввод. */
QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled,
QDoubleSpinBox:disabled, QDateEdit:disabled, QPlainTextEdit:disabled,
QTextEdit:disabled {{
    background: {Palette.SURFACE_ALT};
    color: {Palette.TEXT_FAINT};
    border-color: {Palette.BORDER};
}}
QLineEdit#Path {{ font-family: {_MONO_FONTS}; font-size: 12px; }}

QComboBox::drop-down {{ border: none; width: 22px; }}
/* Поле даты с календарём — то же поле со стрелкой, что и список: без этих
   правил оно рисовалось системным, ниже и с прямыми углами. */
QDateEdit::drop-down {{ border: none; width: 22px; }}
QDateEdit::down-arrow {{ image: url("{_CHEVRON_DOWN}"); width: 9px; height: 9px; }}
QComboBox QAbstractItemView {{
    background: {Palette.SURFACE};
    border: 1px solid {Palette.BORDER};
    border-radius: {Metrics.RADIUS_SM}px;
    selection-background-color: {Palette.PRIMARY_SOFT};
    selection-color: {Palette.TEXT};
    padding: 4px;
}}

QTableView {{
    background: {Palette.SURFACE};
    border: 1px solid {Palette.BORDER};
    border-radius: {Metrics.RADIUS}px;
    gridline-color: {Palette.BORDER};
    selection-background-color: {Palette.SELECTION};
    selection-color: {Palette.TEXT};
    alternate-background-color: {Palette.SURFACE_ALT};
}}
QTableView::item {{ padding: 6px 8px; border: none; }}
QTableView::item:hover {{ background: {Palette.PRIMARY_SOFT}; }}
QTableView::item:selected {{ background: {Palette.SELECTION}; color: {Palette.TEXT}; }}

QHeaderView::section {{
    background: {Palette.SURFACE_ALT};
    border: none;
    border-bottom: 1px solid {Palette.BORDER};
    border-right: 1px solid {Palette.BORDER};
    padding: 9px 8px;
    font-weight: 600;
    font-size: 12px;
    color: {Palette.TEXT_MUTED};
}}
QHeaderView::section:hover {{ background: {Palette.PRIMARY_SOFT}; color: {Palette.PRIMARY}; }}
QTableCornerButton::section {{ background: {Palette.SURFACE_ALT}; border: none; }}

/* Календарь в поле даты. Правила выше — про таблицы данных, и внутренней
   таблице календаря они не годятся: отступы ячеек в 6 пикселей разносят сетку
   дней, а системная синяя шапка навигации спорит со всем остальным окном. */
QCalendarWidget {{ background: {Palette.SURFACE}; }}
QCalendarWidget QWidget#qt_calendar_navigationbar {{
    background: {Palette.SURFACE};
    border-bottom: 1px solid {Palette.BORDER};
}}
QCalendarWidget QToolButton {{
    background: transparent;
    border: none;
    border-radius: {Metrics.RADIUS_SM}px;
    padding: 3px 6px;
    font-size: 13px;
    font-weight: 600;
    color: {Palette.TEXT};
}}
QCalendarWidget QToolButton:hover {{
    background: {Palette.PRIMARY_SOFT};
    color: {Palette.PRIMARY};
}}
QCalendarWidget QToolButton::menu-indicator {{ image: none; }}
QCalendarWidget QAbstractItemView {{
    background: {Palette.SURFACE};
    border: none;
    outline: none;
    font-size: 12px;
    selection-background-color: {primary_fill};
    selection-color: {Palette.TEXT_ON_PRIMARY};
}}
QCalendarWidget QAbstractItemView::item {{ padding: 0; }}
QCalendarWidget QAbstractItemView::item:hover {{ background: {Palette.PRIMARY_SOFT}; }}
/* Выбранный день — заливкой: бледная подсветка из правил таблиц теряется
   среди соседних чисел, а выбор даты нужно видеть с первого взгляда. */
QCalendarWidget QAbstractItemView::item:selected {{
    background: {primary_fill};
    color: {Palette.TEXT_ON_PRIMARY};
}}

QListWidget {{
    background: {Palette.SURFACE};
    border: 1px solid {Palette.BORDER};
    border-radius: {Metrics.RADIUS_SM}px;
    padding: 4px;
    outline: none;
}}
QListWidget::item {{ border-radius: {Metrics.RADIUS_SM}px; padding: 7px 9px; margin: 1px 0; }}
QListWidget::item:hover {{ background: {Palette.SURFACE_ALT}; }}
QListWidget::item:selected {{ background: {Palette.PRIMARY_SOFT}; color: {Palette.TEXT}; }}

QScrollBar:vertical {{ background: transparent; width: 11px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {Palette.BORDER_STRONG}; border-radius: 5px; min-height: 32px; }}
QScrollBar::handle:vertical:hover {{ background: {Palette.TEXT_FAINT}; }}
QScrollBar:horizontal {{ background: transparent; height: 11px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: {Palette.BORDER_STRONG}; border-radius: 5px; min-width: 32px; }}
QScrollBar::handle:horizontal:hover {{ background: {Palette.TEXT_FAINT}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; width: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

QProgressBar {{
    background: {Palette.BORDER};
    border: none;
    border-radius: 3px;
    height: 6px;
    text-align: center;
}}
QProgressBar::chunk {{ background: {Palette.PRIMARY}; border-radius: 3px; }}

QCheckBox, QRadioButton {{ spacing: 8px; padding: 3px 0; }}
QCheckBox::indicator, QRadioButton::indicator {{
    width: 17px; height: 17px;
    border: 1px solid {Palette.BORDER_STRONG};
    border-radius: 4px;
    background: {Palette.SURFACE};
}}
QCheckBox::indicator:hover {{ border-color: {Palette.PRIMARY}; }}
QCheckBox::indicator:checked {{
    background: {primary_fill};
    border-color: {primary_fill};
    image: url("{_CHECK_ICON}");
}}
QCheckBox::indicator:checked:hover {{ background: {Palette.PRIMARY_HOVER}; }}
QCheckBox::indicator:disabled {{ background: {Palette.SURFACE_ALT}; border-color: {Palette.BORDER}; }}

QSpinBox::up-button, QDoubleSpinBox::up-button,
QSpinBox::down-button, QDoubleSpinBox::down-button {{
    width: 18px;
    border: none;
    background: transparent;
    subcontrol-origin: border;
}}
QSpinBox::up-button, QDoubleSpinBox::up-button {{
    subcontrol-position: top right;
    image: url("{_CHEVRON_UP}");
}}
QSpinBox::down-button, QDoubleSpinBox::down-button {{
    subcontrol-position: bottom right;
    image: url("{_CHEVRON_DOWN}");
}}
QComboBox::down-arrow {{ image: url("{_CHEVRON_DOWN}"); width: 9px; height: 9px; }}
QSpinBox::up-button:hover, QDoubleSpinBox::up-button:hover,
QSpinBox::down-button:hover, QDoubleSpinBox::down-button:hover {{
    background: {Palette.PRIMARY_SOFT};
}}
QRadioButton::indicator {{ border-radius: 9px; }}
QRadioButton::indicator:checked {{ background: {Palette.PRIMARY}; border: 5px solid {Palette.SURFACE}; }}

QSplitter::handle {{ background: transparent; }}
QSplitter::handle:horizontal {{ width: 8px; }}
QSplitter::handle:hover {{ background: {Palette.BORDER}; }}

QMenu {{
    background: {Palette.SURFACE};
    border: 1px solid {Palette.BORDER};
    border-radius: {Metrics.RADIUS_SM}px;
    padding: 5px;
}}
QMenu::item {{ padding: 7px 24px 7px 12px; border-radius: 5px; }}
QMenu::item:selected {{ background: {Palette.PRIMARY_SOFT}; color: {Palette.PRIMARY}; }}
QMenu::separator {{ height: 1px; background: {Palette.BORDER}; margin: 5px 8px; }}

QToolTip {{
    background: {tooltip_fill};
    color: {tooltip_text};
    border: none;
    border-radius: {Metrics.RADIUS_SM}px;
    padding: 6px 9px;
}}

QDialog {{ background: {Palette.BG}; }}
QScrollArea {{ background: transparent; border: none; }}
QScrollArea > QWidget > QWidget {{ background: transparent; }}

/* Вкладки — подписи с чертой под открытой, а не серые ярлычки: рядом с
   карточками системные вкладки выглядели деталью из другой программы.
   Начертание у открытой то же, что у остальных: ширину вкладки Qt считает
   по обычному шрифту, и жирная подпись обрезалась бы. */
QTabWidget::pane {{ border: none; border-top: 1px solid {Palette.BORDER}; }}
QTabBar {{ qproperty-drawBase: 0; background: transparent; }}
QTabBar::tab {{
    background: transparent;
    border: none;
    border-bottom: 2px solid transparent;
    padding: 8px 14px;
    margin-right: 2px;
    font-weight: 500;
    color: {Palette.TEXT_MUTED};
}}
QTabBar::tab:hover {{ color: {Palette.TEXT}; border-bottom-color: {Palette.BORDER_STRONG}; }}
QTabBar::tab:selected {{ color: {Palette.PRIMARY}; border-bottom-color: {Palette.PRIMARY}; }}
QTabBar::tab:disabled {{ color: {Palette.TEXT_FAINT}; }}
QGroupBox {{
    background: {Palette.SURFACE};
    border: 1px solid {Palette.BORDER};
    border-radius: {Metrics.RADIUS}px;
    margin-top: 14px;
    padding: 14px;
    font-weight: 600;
}}
QGroupBox::title {{ subcontrol-origin: margin; left: 14px; padding: 0 5px; color: {Palette.TEXT_MUTED}; }}
"""


STYLESHEET = _stylesheet()
