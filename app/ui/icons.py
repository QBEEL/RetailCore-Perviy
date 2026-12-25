"""Иконки qtawesome с единой палитрой и запасным вариантом без библиотеки."""
from __future__ import annotations

from PySide6.QtGui import QIcon

from .resources import asset
from .theme import Palette

try:
    import qtawesome
except ImportError:  # приложение остаётся работоспособным без иконочного шрифта
    qtawesome = None

NAMES = {
    "match": "mdi6.compare-horizontal",
    "catalog": "mdi6.database-search",
    "order": "mdi6.clipboard-arrow-right-outline",
    "price": "mdi6.currency-rub",
    "suppliers": "mdi6.truck-outline",
    "payments": "mdi6.calendar-month-outline",
    "claims": "mdi6.package-variant-closed-remove",
    "report": "mdi6.file-chart-outline",
    "budget": "mdi6.wallet-outline",
    "chart": "mdi6.chart-bar",
    "settings": "mdi6.tune-variant",
    "open": "mdi6.folder-open-outline",
    "run": "mdi6.play-circle-outline",
    "save": "mdi6.content-save-outline",
    "search": "mdi6.magnify",
    "clear": "mdi6.close-circle-outline",
    "link": "mdi6.link-variant",
    "unlink": "mdi6.link-variant-off",
    "check": "mdi6.check-circle",
    "warning": "mdi6.alert-circle",
    "error": "mdi6.close-circle",
    "info": "mdi6.information",
    "question": "mdi6.help-circle",
    "copy": "mdi6.content-copy",
    "columns": "mdi6.view-column-outline",
    "filter": "mdi6.filter-variant",
    "card": "mdi6.card-text-outline",
    "recent": "mdi6.history",
    "calendar": "mdi6.calendar-outline",
    "file": "mdi6.file-excel-outline",
    "reset": "mdi6.backup-restore",
    "chevron": "mdi6.chevron-right",
    "chevron-left": "mdi6.chevron-left",
    "export": "mdi6.file-export-outline",
    "download": "mdi6.download",
    "aliases": "mdi6.bookmark-multiple-outline",
    "star": "mdi6.star-outline",
    "update": "mdi6.arrow-up-bold-circle-outline",
    "history": "mdi6.database-clock-outline",
    "compare": "mdi6.compare",
    "trash": "mdi6.trash-can-outline",
    "folder": "mdi6.folder-cog-outline",
    "admin": "mdi6.shield-account-outline",
    "refresh": "mdi6.refresh",
    "plus": "mdi6.plus-circle-outline",
    "edit": "mdi6.pencil-outline",
    "key": "mdi6.key-variant",
    "marking": "mdi6.barcode-scan",
    "label": "mdi6.label-outline",
    "notes": "mdi6.notebook-outline",
    "certificate": "mdi6.certificate-outline",
    "close": "mdi6.close",
    "expand": "mdi6.arrow-expand-vertical",
    "collapse": "mdi6.arrow-collapse-vertical",
    "mail": "mdi6.email-outline",
    "send": "mdi6.send-outline",
}


def icon(name: str, color: str = Palette.TEXT_MUTED, size: int | None = None) -> QIcon:
    if qtawesome is None:
        return QIcon()
    options = {"color": color, "color_active": color}
    if size:
        options["scale_factor"] = size / 16
    return qtawesome.icon(NAMES.get(name, name), **options)


def navigation_icon(name: str) -> QIcon:
    """Цветная иллюстрация для бокового меню."""
    path = asset(f"navigation/{name}.png")
    return QIcon(str(path)) if path.is_file() else icon(name)


def marking_icon(name: str) -> QIcon:
    """Иллюстрация действия в разделе маркировки."""
    path = asset(f"marking/{name}.png")
    return QIcon(str(path)) if path.is_file() else navigation_icon(name)


def available() -> bool:
    return qtawesome is not None


def app_icon() -> QIcon:
    """Иконка приложения: окно, панель задач, файл .exe."""
    path = asset("app.ico")
    return QIcon(str(path)) if path.exists() else icon("match", Palette.PRIMARY)
