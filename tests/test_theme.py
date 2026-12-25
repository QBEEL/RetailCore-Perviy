"""Тесты темы: светлая палитра не зависит от оформления системы."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from textwrap import dedent

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtGui import QColor, QPalette  # noqa: E402

from app.ui.theme import Palette, light_palette  # noqa: E402
from app.ui.widgets.calendar_grid import DARK_HEAT_COLORS  # noqa: E402


def test_light_palette_uses_theme_tokens() -> None:
    """Фон вкладок и списков — из токенов темы, а не из системной палитры.

    На Mac с тёмным оформлением системная палитра тёмная, и страницы вкладок
    «Календарь» и «Таблица», которые таблица стилей не закрашивает, чернели.
    """
    palette = light_palette()
    assert palette.color(QPalette.ColorRole.Window).name() == Palette.BG
    assert palette.color(QPalette.ColorRole.Base).name() == Palette.SURFACE
    assert palette.color(QPalette.ColorRole.Text).name() == Palette.TEXT
    assert palette.color(QPalette.ColorRole.WindowText).name() == Palette.TEXT


def _luminance(value: str) -> float:
    color = QColor(value)
    rgb = [channel / 12.92 if channel <= 0.04045 else ((channel + 0.055) / 1.055) ** 2.4
           for channel in color.getRgbF()[:3]]
    return sum(channel * weight for channel, weight in zip(rgb, (0.2126, 0.7152, 0.0722)))


def test_dark_heatmaps_have_distinct_levels_and_readable_text() -> None:
    for scheme in DARK_HEAT_COLORS.values():
        previous = _luminance("#1c2737")
        for foreground, background in scheme:
            fill = _luminance(background)
            assert fill > previous + 0.02
            light, dark = sorted((_luminance(foreground), fill), reverse=True)
            assert (light + 0.05) / (dark + 0.05) >= 4.5
            previous = fill


def test_switch_updates_calendar_preview_and_saved_theme(tmp_path: Path) -> None:
    # Отдельный QApplication, чтобы глобальная тема меняла только окна теста.
    script = dedent("""
        import sys
        from datetime import date

        from PySide6.QtGui import QPalette
        from PySide6.QtWidgets import QApplication, QLabel

        from app.core.payments import Payment, store
        from app.core.settings import AppSettings
        from app.ui.payments_page import PaymentsPage
        from app.ui.settings_page import SettingsPage
        from app.ui.theme import apply_theme

        application = QApplication([])
        apply_theme(application, False)
        settings = AppSettings(_path=sys.argv[1])
        store.online = lambda: False
        page = PaymentsPage(settings, lambda *_: None)
        moment = date(2026, 9, 10)
        page.year, page.month = moment.year, moment.month
        page.rows = [Payment(pay_date=moment, amount=100_000)]
        page.refresh_calendar()
        cell = next(cell for cell in page.grid.cells if cell.day == moment)
        light_style = cell.styleSheet()
        settings_page = SettingsPage(settings, lambda *_: None)
        settings_page.theme_changed.connect(page.refresh_theme)

        settings_page.dark_mode_switch.setChecked(True)
        assert AppSettings.load(settings._path).dark_mode
        assert application.palette().color(QPalette.ColorRole.Window).lightness() < 60
        assert 'background: #293f62' in cell.styleSheet()
        caption = '\\u2264 500 000'
        preview = next(label for label in settings_page.heatmap_preview.findChildren(QLabel)
                       if label.text() == caption)
        legend = next(label for label in page.legend.findChildren(QLabel) if label.text() == caption)
        assert preview.styleSheet() == legend.styleSheet()

        settings_page.dark_mode_switch.setChecked(False)
        assert not AppSettings.load(settings._path).dark_mode
        assert cell.styleSheet() == light_style
    """)
    result = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path / "settings.json")],
        cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr
