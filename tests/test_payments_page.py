"""Календарь оплат и перенос платежей на другой день на временной базе."""
from __future__ import annotations

import os
import sys
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QItemSelectionModel, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QMessageBox

from app.core.payments import Day, Payment, PaymentStatus, data, store
from app.core.settings import AppSettings, PaymentHeatmapStyle
from app.ui.widgets.calendar_grid import DayCell, payment_ids, payment_mime

DAY = date(2026, 9, 10)
TARGET = date(2026, 9, 17)


@pytest.fixture(scope="module")
def application():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def page(application, monkeypatch, tmp_path):
    """Страница оплат на временной базе, без общей и без фоновой перезагрузки."""
    from app.ui import payments_page as module

    database = str(tmp_path / "payments.db")
    monkeypatch.setattr(store, "database_path", lambda: database)
    monkeypatch.setattr(data, "online", lambda: False)

    for amount, status, name in [
        (10000.0, PaymentStatus.PLANNED, "Альфа"),
        (20000.0, PaymentStatus.PLANNED, "Бета"),
        (30000.0, PaymentStatus.OVERDUE, "Гамма"),
        (40000.0, PaymentStatus.PAID, "Дельта"),
    ]:
        store.save_payment(Payment(amount=amount, pay_date=DAY, status=status, recipient=name))

    toasts: list[tuple[str, object]] = []
    settings = AppSettings(_path=str(tmp_path / "settings.json"))
    widget = module.PaymentsPage(settings, lambda text, kind: toasts.append((text, kind)))
    widget.toasts = toasts
    widget.rows = store.list_payments()
    # Перезагрузка уходит в поток и тянет за собой общую базу: для переноса
    # важно, что легло в базу, а не как страница себя перерисовала.
    monkeypatch.setattr(widget, "reload", lambda **kwargs: None)
    return widget


def rows_by_name(name: str) -> Payment:
    return next(p for p in store.list_payments() if p.recipient == name)


def ids_of(page, *names: str) -> list[int]:
    return [p.id for p in page.rows if p.recipient in names]


def test_тепловая_карта_темнеет_по_сумме_и_совпадает_со_шкалой(page, application):
    page.year, page.month = DAY.year, DAY.month
    page.settings.payment_levels = [10_000, 20_000, 30_000]
    page.rows = [
        Payment(pay_date=date(2026, 9, day), amount=amount, status=PaymentStatus.PLANNED)
        for day, amount in enumerate((10_000, 20_000, 30_000, 30_001), start=8)
    ]
    page.rows.append(Payment(
        pay_date=date(2026, 9, 8), amount=50_000, status=PaymentStatus.CANCELLED))
    page.refresh_calendar()
    page.resize(1400, 900)
    page.show()
    try:
        application.processEvents()
        cells = {cell.day: cell for cell in page.grid.cells}
        backgrounds = []
        for day in range(7, 12):
            cell = cells[date(2026, 9, day)]
            image = cell.grab().toImage()
            backgrounds.append(image.pixelColor(image.width() // 2, image.height() - 3))
        lightness = [color.lightness() for color in backgrounds]
        assert all(a > b for a, b in zip(lightness, lightness[1:]))
        assert cells[date(2026, 9, 8)].total.text() == "10 тыс"

        labels = {label.text(): label for label in page.legend.findChildren(QLabel)}
        for caption, color in zip(("≤ 10 000", "≤ 20 000", "≤ 30 000", "> 30 000"),
                                  backgrounds[1:]):
            assert f"background: {color.name()}" in labels[caption].styleSheet()

        page.hide()
        page.settings.payment_levels = [40_000, 50_000, 60_000]
        page.show()
        application.processEvents()
        cell = cells[date(2026, 9, 11)]
        image = cell.grab().toImage()
        assert image.pixelColor(image.width() // 2, image.height() - 3) == backgrounds[1]
    finally:
        page.close()


def test_стиль_карты_из_настроек_сохраняется_и_появляется_в_календаре(
    page, application, monkeypatch,
):
    from app.ui.settings_page import SettingsPage

    monkeypatch.setattr(SettingsPage, "_refresh_snapshots_info", lambda self: None)
    page.year, page.month = DAY.year, DAY.month
    page.refresh_calendar()
    settings_page = SettingsPage(page.settings, lambda *_: None)
    cell = next(cell for cell in page.grid.cells if cell.day == DAY)
    blue_cell_style = cell.styleSheet()

    combo = settings_page.heatmap_style
    combo.setCurrentIndex(combo.findData(PaymentHeatmapStyle.GREEN.value))
    assert AppSettings.load(page.settings._path).payment_heatmap_style is PaymentHeatmapStyle.GREEN

    page.show()
    try:
        application.processEvents()
        assert cell.styleSheet() != blue_cell_style
        preview = {label.text(): label for label in settings_page.heatmap_preview.findChildren(QLabel)}
        legend = {label.text(): label for label in page.legend.findChildren(QLabel)}
        assert preview["≤ 500 000"].styleSheet() == legend["≤ 500 000"].styleSheet()
        assert "background: #e8f6ee" in cell.styleSheet()
    finally:
        page.close()
        settings_page.close()


def test_аналитика_показывает_расходы_без_блока_рекомендаций(page):
    page.tabs.setCurrentIndex(2)
    page._refresh_views()
    texts = {label.text() for label in page.tabs.currentWidget().findChildren(QLabel)}
    assert "Подсказки по истории" not in texts
    assert "Рейтинг поставщиков" in texts
    assert "Расходы по поставщикам (топ-10)" in texts


def test_панель_оплат_появляется_после_щелчка_по_дню(page, application):
    page.year, page.month = DAY.year, DAY.month
    page.refresh_calendar()
    page.resize(1400, 900)
    page.show()
    try:
        application.processEvents()
        assert not page.day_panel.isVisible()
        full_width = page.grid.width()

        cell = next(cell for cell in page.grid.cells if cell.day == DAY)
        QTest.mouseClick(cell, Qt.MouseButton.LeftButton)
        application.processEvents()
        assert page.day_panel.isVisible()
        assert page.grid.width() < full_width
        assert page.selected_day == DAY
        assert page.day_list.count() == 4

        empty_cell = next(cell for cell in page.grid.cells if cell.day == TARGET)
        QTest.mouseClick(empty_cell, Qt.MouseButton.LeftButton)
        assert page.selected_day == TARGET
        assert page.day_panel.isVisible()
        assert page.day_list.count() == 0
        assert page.day_add.isEnabled()

        QTest.mouseClick(page.day_close, Qt.MouseButton.LeftButton)
        page.refresh_calendar()
        application.processEvents()
        assert page.selected_day is None
        assert not page.day_panel.isVisible()
        assert page.grid.width() == full_width

        QTest.mouseClick(cell, Qt.MouseButton.LeftButton)
        assert page.day_panel.isVisible()
        assert page.day_list.count() == 4
    finally:
        page.close()


def test_перенос_выбранных_оплат_меняет_дату_и_статус(page):
    page.move_payments(ids_of(page, "Альфа", "Гамма"), TARGET)

    for name in ("Альфа", "Гамма"):
        moved = rows_by_name(name)
        assert moved.pay_date == TARGET
        assert moved.status is PaymentStatus.MOVED
    # Не выбранное остаётся на месте — переносится ровно выделение.
    assert rows_by_name("Бета").pay_date == DAY
    assert page.toasts[-1][0].startswith("2 оплаты: перенесено на 17.09.2026")


def test_оплаченное_из_выделения_пропускается(page):
    page.move_payments(ids_of(page, "Альфа", "Дельта"), TARGET)

    assert rows_by_name("Альфа").pay_date == TARGET
    paid = rows_by_name("Дельта")
    assert paid.pay_date == DAY
    assert paid.status is PaymentStatus.PAID


def test_переносить_нечего_если_выбрано_только_оплаченное(page):
    page.move_payments(ids_of(page, "Дельта"), TARGET)

    assert rows_by_name("Дельта").pay_date == DAY
    assert "Переносить нечего" in page.toasts[-1][0]


def test_перенос_на_тот_же_день_ничего_не_меняет(page):
    page.move_payments(ids_of(page, "Альфа"), DAY)

    assert rows_by_name("Альфа").status is PaymentStatus.PLANNED


def test_день_целиком_переносится_после_подтверждения(page, monkeypatch):
    monkeypatch.setattr(QMessageBox, "question",
                        staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes))
    page.move_payments(ids_of(page, "Альфа", "Бета", "Гамма"), TARGET, True)

    assert {rows_by_name(n).pay_date for n in ("Альфа", "Бета", "Гамма")} == {TARGET}


def test_отказ_от_переноса_дня_ничего_не_трогает(page, monkeypatch):
    monkeypatch.setattr(QMessageBox, "question",
                        staticmethod(lambda *a, **k: QMessageBox.StandardButton.No))
    page.move_payments(ids_of(page, "Альфа", "Бета", "Гамма"), TARGET, True)

    assert {rows_by_name(n).pay_date for n in ("Альфа", "Бета", "Гамма")} == {DAY}


def test_одна_оплата_за_клетку_переносится_без_вопроса(page, monkeypatch):
    """Подтверждают перенос дня, а не единственной оплаты в нём."""
    monkeypatch.setattr(QMessageBox, "question",
                        staticmethod(lambda *a, **k: pytest.fail("лишний вопрос")))
    page.move_payments(ids_of(page, "Альфа"), TARGET, True)

    assert rows_by_name("Альфа").pay_date == TARGET


def test_список_дня_отдаёт_в_перенос_только_неоплаченное(page):
    day = Day(day=DAY, payments=list(page.rows))
    page.show_day(day)
    page.day_list.selectAll()

    chosen = page.day_list.selected_ids()
    assert set(chosen) == set(ids_of(page, "Альфа", "Бета", "Гамма"))
    assert rows_by_name("Дельта").id not in chosen


def test_выделение_из_одной_строки_переносит_её_одну(page):
    page.show_day(Day(day=DAY, payments=list(page.rows)))
    row = next(i for i in range(page.day_list.count())
               if page.day_list.item(i).text().find("Бета") >= 0)
    page.day_list.setCurrentRow(row, QItemSelectionModel.SelectionFlag.ClearAndSelect)

    page.move_payments(page.day_list.selected_ids(), TARGET)

    assert rows_by_name("Бета").pay_date == TARGET
    assert rows_by_name("Альфа").pay_date == DAY


def test_клетка_дня_отдаёт_идентификаторы_переноса(page):
    cell = DayCell()
    cell.show_day(DAY, Day(day=DAY, payments=list(page.rows)))
    seen: list[tuple] = []
    cell.payments_dropped.connect(lambda ids, day, whole: seen.append((ids, day, whole)))

    # Приход переноса — то же, что делает Qt при отпускании кнопки над клеткой.
    cell.payments_dropped.emit(payment_ids(payment_mime(ids_of(page, "Альфа"))), TARGET, False)

    assert seen == [([rows_by_name("Альфа").id], TARGET, False)]


# --- проверка дублей ----------------------------------------------------------

def test_кнопка_дублей_видна_только_администратору_общей_базы(page, monkeypatch):
    from app.core.payments import transport

    assert page._may_check_duplicates()
    monkeypatch.setattr(transport.session, "token", "t")
    monkeypatch.setattr(transport.session, "base_url", "http://сервер")
    monkeypatch.setattr(transport.session, "is_admin", False)
    assert not page._may_check_duplicates()
    monkeypatch.setattr(transport.session, "is_admin", True)
    assert page._may_check_duplicates()


def test_окно_дублей_отмечает_уверенные_и_отдаёт_отмеченное(page, monkeypatch):
    from app.core.payments import duplicates
    from app.ui.widgets import payment_dialogs

    monkeypatch.setattr(payment_dialogs, "run_task", lambda *args, **kwargs: None)
    sure = duplicates.Suspect(
        duplicates.DuplicateKind.DOUBLE, "НеваЛайн ООО",
        manual=[Payment(id=1, amount=800_000.0, pay_date=DAY, recipient="НеваЛайн ООО")],
        requests=[Payment(id=2, amount=800_000.0, pay_date=DAY, recipient="НеваЛайн ООО",
                          doc_number="IP00-1")])
    doubtful = duplicates.Suspect(
        duplicates.DuplicateKind.DOUBLE, "Сафило СНГ ООО", confident=False,
        manual=[Payment(id=3, amount=500_000.0, pay_date=DAY, recipient="Сафило СНГ ООО")],
        requests=[Payment(id=4, amount=900_000.0, pay_date=DAY, recipient="Сафило СНГ ООО",
                          doc_number="IP00-2")])

    dialog = payment_dialogs.DuplicatesDialog(parent=page)
    dialog._found([sure, doubtful])

    assert dialog.tree.topLevelItemCount() == 2
    assert dialog._checked() == [sure]
    assert dialog.apply_button.isEnabled()
    assert dialog.tree.topLevelItem(0).childCount() == 2

    dialog.kind_filter.setCurrentIndex(dialog.kind_filter.findData("check"))
    assert dialog.tree.topLevelItemCount() == 1
    assert dialog._checked() == []
    assert not dialog.apply_button.isEnabled()


def test_пустая_проверка_дублей_говорит_что_дублей_нет(page, monkeypatch):
    from app.ui.widgets import payment_dialogs

    monkeypatch.setattr(payment_dialogs, "run_task", lambda *args, **kwargs: None)
    dialog = payment_dialogs.DuplicatesDialog(parent=page)
    dialog._found([])
    assert "не найдено" in dialog.summary.text()
    assert not dialog.apply_button.isEnabled()
