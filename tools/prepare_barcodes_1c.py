"""Выделить артикулы из счёта Excel и сопоставить штрихкоды для 1С."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.invoice_articles import prepare, result_path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Счёт в Excel")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--catalog", type=Path, help="Таблица артикулов и штрихкодов")
    mode.add_argument("--articles-only", action="store_true", help="Артикул, наименование и количество")
    parser.add_argument("--output", type=Path, help="Новый файл результата")
    args = parser.parse_args()
    destination = args.output or result_path(args.source, articles_only=args.articles_only)
    try:
        count, with_barcode, complete = prepare(
            args.source, destination, args.catalog, articles_only=args.articles_only)
    except (ValueError, OSError) as exc:
        parser.exit(1, f"{exc}\n")
    if args.articles_only:
        print(f"Позиции: {count}. Файл: {destination}")
        return
    print(f"Позиции: {count}. Со штрихкодом: {with_barcode}. Файл: {destination}")
    if not complete:
        print("Для листа загрузки 1С дополните справочник, см. колонку «Проверка».")


if __name__ == "__main__":
    main()
