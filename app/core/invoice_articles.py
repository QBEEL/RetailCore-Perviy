"""Артикулы из счёта Excel и сопоставление со справочником 1С."""
from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory

from openpyxl import Workbook
from openpyxl.styles import Alignment
from openpyxl.utils import get_column_letter

from . import sheets, workbook
from .marking.onec import BARCODE_TITLES, CODE_TITLES, COLUMNS, FEATURE_TITLES
from .normalize import normalize_text
from .price_labels import clean_barcode

ARTICLE_AT_END = re.compile(r"\s*\bАртикул\s*:\s*([^\s]+)\s*$", re.IGNORECASE)
ARTICLE_AT_START = re.compile(r"^([\w./-]*\d[\w./-]*)\s+(.+)$")
BARCODE_HEADERS = {*map(normalize_text, BARCODE_TITLES), "значениештрихкода"}


def _column_map(row: tuple, aliases: dict[str, set[str]]) -> dict[str, int]:
    columns = {}
    for index, value in enumerate(row):
        title = normalize_text(value)
        if title.startswith("наименование товара "):
            title = "наименование товара"
        for role, names in aliases.items():
            if title in names:
                columns.setdefault(role, index)
    return columns


def _value(row: tuple, index: int | None):
    return row[index] if index is not None and index < len(row) else None


def _read_invoice(path: Path):
    aliases = {
        "name": {"наименование товара", "наименование", "товар", "номенклатура"},
        "quantity": {"кол во", "количество"},
        "article": {"артикул"},
        "barcode": BARCODE_HEADERS,
    }
    book = workbook.open_workbook(str(path), read_only=True)
    try:
        columns = {}
        for row in book.active.values:
            if not columns:
                found = _column_map(row, aliases)
                if {"quantity", "name"} <= found.keys():
                    columns = found
                continue
            name = " ".join(str(_value(row, columns["name"]) or "").split())
            quantity = _value(row, columns["quantity"])
            if not name or type(quantity) not in (int, float):
                continue
            explicit = clean_barcode(_value(row, columns.get("article")))
            if suffix := ARTICLE_AT_END.search(name):
                suffix_article = suffix[1]
                name = name[:suffix.start()].strip()
            else:
                suffix_article = ""
            prefix = ARTICLE_AT_START.fullmatch(name)
            article = explicit or suffix_article or (prefix[1] if prefix else "")
            if prefix and prefix[1].casefold() == article.casefold():
                name = prefix[2]
            barcode = clean_barcode(_value(row, columns.get("barcode")))
            yield article, name, quantity, barcode
    finally:
        book.close()


def _read_catalog(path: Path) -> dict[str, set[tuple[str, str, str]]]:
    aliases = {
        "article": {"артикул"},
        "barcode": BARCODE_HEADERS,
        "code": set(CODE_TITLES),
        "feature": set(FEATURE_TITLES),
    }
    catalog: dict[str, set[tuple[str, str, str]]] = defaultdict(set)
    book = workbook.open_workbook(str(path), read_only=True)
    try:
        columns = {}
        for row in book.active.values:
            if not columns:
                found = _column_map(row, aliases)
                if {"article", "barcode"} <= found.keys():
                    columns = found
                continue
            article = clean_barcode(_value(row, columns["article"])).casefold()
            barcode = clean_barcode(_value(row, columns["barcode"]))
            if article and barcode:
                code = clean_barcode(_value(row, columns.get("code")))
                feature = _value(row, columns.get("feature"))
                catalog[article].add((code, str(feature).strip() if feature is not None else "", barcode))
        if not columns:
            raise ValueError("В справочнике нужны колонки «Артикул» и «Штрихкод».")
    finally:
        book.close()
    return catalog


def _write_rows(sheet, titles, data, widths) -> None:
    sheets.head(sheet, 1, list(titles))
    for number, row in enumerate(data, 2):
        sheets.row(sheet, number, list(row), stripe=number % 2 == 0)
        for cell in sheet[number]:
            if isinstance(cell.value, str):
                workbook.as_text(cell)
                cell.number_format = "@"
    for index, width in enumerate(widths, 1):
        sheet.column_dimensions[get_column_letter(index)].width = width
    sheet.auto_filter.ref = sheet.dimensions


def result_path(source: Path, *, articles_only: bool = False) -> Path:
    suffix = "артикулы" if articles_only else "для 1С"
    return source.with_name(f"{source.stem} — {suffix}.xlsx")


def prepare(source: Path, destination: Path, catalog_path: Path | None = None, *,
            articles_only: bool = False, overwrite: bool = False) -> tuple[int, int, bool]:
    inputs = {path.resolve() for path in (source, catalog_path) if path is not None}
    if destination.resolve() in inputs or (destination.exists() and not overwrite):
        raise ValueError("Выберите имя для нового файла результата.")
    catalog = _read_catalog(catalog_path) if catalog_path is not None else {}
    review, ready = [], []
    for article, name, quantity, barcode in _read_invoice(source):
        code = feature = ""
        matches = catalog.get(article.casefold(), set())
        if barcode:
            matches = {entry for entry in matches if entry[2] == barcode}
        if len(matches) == 1:
            code, feature, barcode = next(iter(matches))
        if not article:
            note = "Артикул не найден"
        elif len(matches) > 1:
            note = "Несколько вариантов в справочнике"
        elif not barcode:
            note = "Штрихкод не найден"
        elif not code:
            note = "Нужен код номенклатуры 1С"
        else:
            note = ""
            ready.append((code, feature, barcode))
        review.append((article, name, quantity, barcode, note))
    if not review:
        raise ValueError("Не найдена таблица товаров с наименованием и количеством.")

    book = Workbook()
    try:
        sheet = book.active
        titles = ("Артикул", "Наименование", "Количество")
        if articles_only:
            sheet.title = "Артикулы"
            _write_rows(sheet, titles, (row[:3] for row in review), (18, 83, 14))
        else:
            sheet.title = "Позиции"
            _write_rows(sheet, (*titles, "Штрихкод", "Проверка"), review, (18, 83, 14, 24, 38))
        for cell in sheet["B"][1:]:
            cell.alignment = Alignment(vertical="center", wrap_text=True)
        complete = not articles_only and len(ready) == len(review)
        if complete:
            _write_rows(book.create_sheet("Лист_1", 0), COLUMNS, dict.fromkeys(ready), (22, 24, 40))
            book.active = 0
        with TemporaryDirectory(dir=destination.parent) as temp_dir:
            temp_file = Path(temp_dir) / "export.xlsx"
            book.save(temp_file)
            if destination.exists() and not overwrite:
                raise ValueError("Выберите имя для нового файла результата.")
            temp_file.replace(destination)
    finally:
        book.close()
    return len(review), sum(bool(row[3]) for row in review), complete
