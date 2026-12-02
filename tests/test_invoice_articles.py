"""Выгрузка артикулов через вкладку «Заказ»."""
from pathlib import Path

import pytest
from openpyxl import Workbook, load_workbook

pytest.importorskip("PySide6")

from PySide6.QtCore import QThreadPool
from PySide6.QtWidgets import QApplication, QFileDialog

from app.core.settings import AppSettings
from app.ui.order_page import OrderPage
from app.ui.widgets.toast import ToastKind


@pytest.mark.parametrize("use_source_as_destination", [False, True])
def test_articles_from_invoice_button(tmp_path, monkeypatch, use_source_as_destination):
    application = QApplication.instance() or QApplication([])
    invoice = tmp_path / "счёт.xlsx"
    book = Workbook()
    book.active["A1"] = "Счёт"
    book.active.append(("Наименование товара", "Кол-во"))
    book.active.append(("RA1CMR231 Набор для примера. Артикул: RA1CMR231", 6))
    book.active.append(("00012 Другой товар", 2))
    book.save(invoice)
    original = invoice.read_bytes()
    messages = []
    page = OrderPage(AppSettings(), lambda *args: messages.append(args))
    destination = invoice if use_source_as_destination else tmp_path / "выгрузка"
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: (str(invoice), ""))

    def save_dialog(parent, caption, suggested, filters):
        assert Path(suggested).name == "счёт — артикулы.xlsx"
        return str(destination), ""

    monkeypatch.setattr(QFileDialog, "getSaveFileName", save_dialog)

    page.articles_button.click()
    assert not page.articles_button.isEnabled()
    assert QThreadPool.globalInstance().waitForDone(5000)
    application.processEvents()

    assert page.articles_button.isEnabled()
    assert invoice.read_bytes() == original
    if use_source_as_destination:
        assert messages[0][1] is ToastKind.ERROR
    else:
        assert messages == [("Сохранено позиций: 2. Файл: выгрузка.xlsx", ToastKind.SUCCESS)]
        result = load_workbook(destination.with_suffix(".xlsx"), read_only=True)
        try:
            assert list(result.active.values) == [
                ("Артикул", "Наименование", "Количество"),
                ("RA1CMR231", "Набор для примера.", 6),
                ("00012", "Другой товар", 2),
            ]
        finally:
            result.close()
