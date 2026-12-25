"""Хранение пользовательских настроек в JSON рядом с профилем пользователя."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from .appdata import APP_NAME, path_to
from .matching import MatchConfig
from .models import DEFAULT_SEARCH_ROLES, DEFAULT_WEIGHTS, FieldRole
from .order import Alias, AliasBook
from .pricing import MatchOptions, SupplierProfile, SupplierProfiles
from .search import SearchConfig

MAX_RECENT = 10

# Поля, которые по умолчанию дозаполняются в целевом файле из каталога.
DEFAULT_FILL_ROLES: tuple[FieldRole, ...] = (FieldRole.EAN, FieldRole.ARTICLE, FieldRole.PRICE)


class PaymentHeatmapStyle(StrEnum):
    BLUE = "blue"
    GREEN = "green"
    WARM = "warm"
    GRAY = "gray"


def settings_path() -> str:
    return path_to("settings.json")


@dataclass
class AppSettings:
    """Все сохраняемые предпочтения приложения."""

    search: SearchConfig = field(default_factory=SearchConfig)
    match: MatchConfig = field(default_factory=MatchConfig)
    fill_roles: list[FieldRole] = field(default_factory=lambda: list(DEFAULT_FILL_ROLES))
    overwrite_filled: bool = False
    recent_source: list[str] = field(default_factory=list)
    recent_target: list[str] = field(default_factory=list)
    extra_sources: list[str] = field(default_factory=list)
    recent_order_source: list[str] = field(default_factory=list)
    recent_order_target: list[str] = field(default_factory=list)
    order_sheets: dict[str, str] = field(default_factory=dict)
    order_aliases: AliasBook = field(default_factory=AliasBook)
    price_match: MatchOptions = field(default_factory=MatchOptions)
    price_skip_unchanged: bool = False
    recent_price_template: list[str] = field(default_factory=list)
    recent_price_supplier: list[str] = field(default_factory=list)
    price_sheets: dict[str, str] = field(default_factory=dict)
    supplier_profiles: SupplierProfiles = field(default_factory=SupplierProfiles)
    window_geometry: str = ""
    dark_mode: bool = False
    window_state: str = ""
    splitter_sizes: list[int] = field(default_factory=list)
    # Боковое меню свёрнуто до колонки иконок — для невысоких и узких экранов.
    sidebar_collapsed: bool = False
    column_overrides: dict[str, dict[int, FieldRole]] = field(default_factory=dict)
    update_check_auto: bool = True
    update_download_auto: bool = True
    update_show_changelog: bool = True
    update_skip_version: str = ""
    update_remind_after: str = ""
    # Версия, чей список изменений человек уже видел. Отстаёт от текущей —
    # значит, программа обновилась, и при запуске показывается «Что нового».
    seen_version: str = ""
    snapshots_enabled: bool = True
    recent_payment_import: list[str] = field(default_factory=list)
    # Пороги суммы за день для цветовой индикации календаря. По умолчанию
    # выбраны по истории оплат: шкала в сотнях тысяч красит красным семь дней
    # из десяти и перестаёт что-либо различать.
    payment_levels: list[float] = field(default_factory=lambda: [500_000.0, 1_500_000.0, 3_000_000.0])
    payment_heatmap_style: PaymentHeatmapStyle = PaymentHeatmapStyle.BLUE
    payment_budget_warn: float = 90.0
    payment_import_reminder: bool = True
    # Панель отбора раскрыта. Свёрнутая освобождает высоту сетке
    # календаря, а выбор запоминается: складывать её каждый запуск заново
    # пришлось бы тому, кто один раз решил, что она мешает.
    payment_filters_open: bool = True
    payment_import_seen: str = ""
    # Человек отметил «Больше не показывать» у напоминания про статью ДДС в
    # заявках на маркетинг: оно показывается при входе в «Оплаты», пока не отмечено.
    payment_dds_notice_hidden: bool = False
    # Адрес общей базы оплат. Пустой означает работу со своей локальной базой —
    # так приложение вело себя до появления сервера, и так оно продолжает
    # работать у того, кому общий доступ не нужен.
    payment_server: str = "https://retail.qbeely.ru"
    payment_login: str = ""
    # Работа на своей базе при действующем входе — режим администратора.
    # Запоминается между запусками: молча вернуть человека в общую базу опаснее,
    # чем оставить его в своей, — во втором случае он это видит в шапке.
    payment_local_base: bool = False
    # Маркировка. Сертификат и организация запоминаются, чтобы вход не начинался
    # каждый раз с выбора; контур — по умолчанию песочница, и попасть в бой
    # можно только выбрав его самому. Токен здесь не хранится: он живёт полчаса
    # и всё равно требует обращения к ключу.
    marking_thumbprint: str = ""
    marking_contour: str = "sandbox"
    marking_inn: str = ""
    marking_organisation: str = ""
    # За кого действует сертификат: список для окна выбора. Хранится потому,
    # что узнаётся он только обращением к закрытому ключу — спрашивать систему
    # заново на каждый вход значит требовать лишний пароль к контейнеру.
    marking_organisations: list[dict[str, str]] = field(default_factory=list)
    # Звук при расхождении на сверке. По умолчанию включён: сверяют, глядя на
    # товар, а не на экран, и расхождение должно быть слышно.
    marking_reconcile_sound: bool = True
    # За сколько дней до конца срока товар на складе помечается «скоро истекает».
    marking_expiry_soon_days: int = 90
    # Срок годности, которого нет в ответе системы (парфюмерия): на сколько лет
    # считать от даты производства, и бренды с другим сроком — «бренд → лет».
    marking_shelf_years: int = 3
    marking_shelf_brands: dict[str, int] = field(default_factory=dict)
    # Выгрузка номенклатуры 1С для сопоставления кодов. Помнится путь, а не
    # содержимое: номенклатура меняется, и читать её надо заново, но выбирать
    # один и тот же файл на каждой поставке — лишнее действие.
    marking_onec_catalog: str = ""
    # Привязки, сделанные руками: GTIN → код номенклатуры, характеристика и
    # название для показа. Товар тот же самый от поставки к поставке, и второй
    # раз спрашивать о нём незачем.
    marking_onec_links: dict[str, dict[str, str]] = field(default_factory=dict)
    # Продажа с выводом из оборота (УПД). Реквизиты продавца и подписанта, ставка
    # НДС и причина вывода — одни на рабочее место; покупатели помнятся по ИНН, а
    # название, цена, страна и декларация товара — по GTIN: продают одно и то же
    # одним и тем же, и второй раз вписывать всё это незачем.
    marking_sale_seller: dict[str, str] = field(default_factory=dict)
    marking_sale_buyers: dict[str, dict[str, str]] = field(default_factory=dict)
    marking_sale_items: dict[str, dict[str, str]] = field(default_factory=dict)
    # Место осуществления деятельности для вывода из оборота: ФИАС адреса и КПП по
    # ИНН участника. Один раз найденное в кабинете второй раз не вписывают.
    marking_places: dict[str, dict[str, str]] = field(default_factory=dict)
    # Туннель через свой сервер включён и поднимается при запуске. Сама ссылка
    # с идентификатором пользователя здесь не хранится: см. core/vpn/manager.py.
    vpn_enabled: bool = False
    # Название сервера, выбранного из подписки: по нему при обновлении списка
    # находится тот же сервер. Название не секретно, в отличие от самой ссылки.
    vpn_server: str = ""
    # Человек согласился, что текст заметки для ИИ-правки уходит на сервер оплат и
    # дальше в Gemini. Спрашивается один раз; заметки сами по себе остаются здесь.
    ai_consent: bool = False
    # Ящик mail.ru человека. Пароль приложения сюда не попадает: он лежит в
    # системном хранилище (core/mail/secret.py), а `settings.json` копируют и
    # пересылают.
    mail_address: str = ""
    # Имя в поле «От кого»: получатель видит «Иван Петров», а не один адрес.
    mail_sender_name: str = ""
    # Кому писали недавно — подсказка в окне письма.
    mail_recent_to: list[str] = field(default_factory=list)
    # Крестик окна прячет программу в трей, а не закрывает: она продолжает
    # следить за заявками Торг-2. Выйти можно из меню значка или по Ctrl+Q.
    tray_on_close: bool = True
    keep_tray_icon: bool = False
    start_in_tray: bool = False
    # Сроки в «Запасе и заказе», в месяцах: на сколько заказывать и когда запаса
    # мало или много. Период выгрузки сюда не входит намеренно: прошлый период
    # на новом файле молча дал бы чужие продажи в месяц.
    restock_target: float = 2.0
    restock_low: float = 1.0
    restock_high: float = 6.0
    # Пароль здесь не хранится намеренно: он спрашивается при каждом запуске.
    _path: str = field(default_factory=settings_path, repr=False)

    @property
    def day_levels(self) -> tuple[float, float, float]:
        """Пороги в том виде, в каком их ждёт расчёт уровня дня."""
        values = sorted(float(v) for v in self.payment_levels[:3] if float(v) > 0)
        if len(values) != 3:
            return (500_000.0, 1_500_000.0, 3_000_000.0)
        return (values[0], values[1], values[2])

    @classmethod
    def load(cls, path: str | None = None) -> "AppSettings":
        target = path or settings_path()
        settings = cls(_path=target)
        try:
            with open(target, encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, json.JSONDecodeError):
            return settings
        settings._apply(data)
        return settings

    def save(self) -> None:
        """Записывает настройки целиком и только после успешной сборки.

        Порядок здесь важнее краткости. Прежняя версия открывала файл на
        запись прямо в `with`, а данные собирала уже внутри: `open(..., "w")`
        обрезал файл сразу, и любая ошибка при сборке оставляла пользователя с
        пустым `settings.json` — без недавних файлов, весов, исключений и
        профилей. Сначала текст, потом временный файл, потом атомарная замена:
        оборвись запись хоть на середине, прежние настройки останутся целыми.
        """
        payload = json.dumps(self._as_dict(), ensure_ascii=False, indent=2)
        if directory := os.path.dirname(self._path):
            os.makedirs(directory, exist_ok=True)
        temporary = f"{self._path}.tmp"
        with open(temporary, "w", encoding="utf-8") as handle:
            handle.write(payload)
        os.replace(temporary, self._path)

    def remember_file(self, path: str, *, source: bool) -> None:
        _remember(self.recent_source if source else self.recent_target, path)

    def remember_order_file(self, path: str, *, source: bool) -> None:
        _remember(self.recent_order_source if source else self.recent_order_target, path)

    def remember_price_file(self, path: str, *, template: bool) -> None:
        _remember(self.recent_price_template if template else self.recent_price_supplier, path)

    def price_sheet_for(self, path: str) -> str:
        return self.price_sheets.get(path, "")

    def remember_price_sheet(self, path: str, sheet: str) -> None:
        if sheet:
            self.price_sheets[path] = sheet

    def order_sheet_for(self, path: str) -> str:
        return self.order_sheets.get(path, "")

    def remember_order_sheet(self, path: str, sheet: str) -> None:
        """Выбранный лист запоминается на файл: в книге с двумя листами
        автоопределение не должно каждый раз переспорить пользователя."""
        if sheet:
            self.order_sheets[path] = sheet

    def overrides_for(self, path: str) -> dict[int, FieldRole]:
        return self.column_overrides.get(path, {})

    def set_overrides(self, path: str, overrides: dict[int, FieldRole]) -> None:
        """Запоминает ручную разметку колонок файла.

        Роли приводятся к перечислению на входе: из выпадающего списка Qt
        отдаёт обычную строку, а не FieldRole, и такое значение ломало бы уже
        сохранение — вместе со всеми остальными настройками.
        """
        cleaned = {
            int(index): role
            for index, value in overrides.items()
            if (role := _role(value)) is not None
        }
        if cleaned:
            self.column_overrides[path] = cleaned
        else:
            self.column_overrides.pop(path, None)

    def _apply(self, data: dict[str, Any]) -> None:
        search = data.get("search", {})
        if roles := search.get("roles"):
            self.search.roles = {r for name in roles if (r := _role(name))}
        for name, value in (search.get("weights") or {}).items():
            if role := _role(name):
                self.search.weights[role] = float(value)
        self.search.fuzzy_enabled = bool(search.get("fuzzy_enabled", self.search.fuzzy_enabled))
        self.search.fuzzy_threshold = float(search.get("fuzzy_threshold", self.search.fuzzy_threshold))
        self.search.min_score = float(search.get("min_score", self.search.min_score))

        match = data.get("match", {})
        self.match.enforce_volume = bool(match.get("enforce_volume", self.match.enforce_volume))
        self.match.volume_tolerance = float(match.get("volume_tolerance", self.match.volume_tolerance))
        self.match.fuzzy_threshold = float(match.get("fuzzy_threshold", self.match.fuzzy_threshold))
        self.match.auto_accept = float(match.get("auto_accept", self.match.auto_accept))

        if fill := data.get("fill_roles"):
            self.fill_roles = [r for name in fill if (r := _role(name))]
        self.overwrite_filled = bool(data.get("overwrite_filled", self.overwrite_filled))
        self.recent_source = [p for p in data.get("recent_source", []) if isinstance(p, str)]
        self.recent_target = [p for p in data.get("recent_target", []) if isinstance(p, str)]
        self.extra_sources = [p for p in data.get("extra_sources", []) if isinstance(p, str)]
        self.recent_order_source = [p for p in data.get("recent_order_source", []) if isinstance(p, str)]
        self.recent_order_target = [p for p in data.get("recent_order_target", []) if isinstance(p, str)]
        self.order_sheets = {
            path: sheet for path, sheet in (data.get("order_sheets") or {}).items()
            if isinstance(path, str) and isinstance(sheet, str)
        }
        self.order_aliases = AliasBook(
            Alias.from_dict(item) for item in (data.get("order_aliases") or [])
            if isinstance(item, dict)
        )
        price = data.get("price_match", {})
        for name in (
            "use_article", "use_ean", "use_sku", "use_name", "use_fuzzy",
            "ignore_case", "ignore_spaces", "ignore_symbols",
        ):
            if name in price:
                setattr(self.price_match, name, bool(price[name]))
        self.price_match.min_score = float(price.get("min_score", self.price_match.min_score))
        self.price_match.separators = str(price.get("separators", self.price_match.separators))
        self.price_match.modifier_separators = str(
            price.get("modifier_separators", self.price_match.modifier_separators))
        self.price_skip_unchanged = bool(data.get("price_skip_unchanged", self.price_skip_unchanged))
        self.recent_price_template = [p for p in data.get("recent_price_template", []) if isinstance(p, str)]
        self.recent_price_supplier = [p for p in data.get("recent_price_supplier", []) if isinstance(p, str)]
        self.price_sheets = {
            path: sheet for path, sheet in (data.get("price_sheets") or {}).items()
            if isinstance(path, str) and isinstance(sheet, str)
        }
        self.supplier_profiles = SupplierProfiles(
            SupplierProfile.from_dict(item) for item in (data.get("supplier_profiles") or [])
            if isinstance(item, dict)
        )

        self.window_geometry = data.get("window_geometry", "")
        self.dark_mode = data.get("dark_mode") is True
        self.window_state = data.get("window_state", "")
        self.splitter_sizes = [int(v) for v in data.get("splitter_sizes", []) if isinstance(v, int)]
        self.sidebar_collapsed = bool(data.get("sidebar_collapsed", self.sidebar_collapsed))
        self.column_overrides = {
            path: {int(index): role for index, name in mapping.items() if (role := _role(name))}
            for path, mapping in (data.get("column_overrides") or {}).items()
        }
        self.update_check_auto = bool(data.get("update_check_auto", self.update_check_auto))
        self.update_download_auto = bool(data.get("update_download_auto", self.update_download_auto))
        self.update_show_changelog = bool(data.get("update_show_changelog", self.update_show_changelog))
        self.update_skip_version = str(data.get("update_skip_version", ""))
        self.update_remind_after = str(data.get("update_remind_after", ""))
        # Настройки есть, а отметки нет — программа обновилась с версии, которая
        # ещё не вела отметку. Это обновление, а не первая установка.
        self.seen_version = str(data.get("seen_version") or "0")
        self.snapshots_enabled = bool(data.get("snapshots_enabled", self.snapshots_enabled))
        self.recent_payment_import = [
            p for p in data.get("recent_payment_import", []) if isinstance(p, str)]
        if levels := data.get("payment_levels"):
            values = [float(v) for v in levels if isinstance(v, (int, float)) and float(v) > 0]
            if len(values) == 3:
                self.payment_levels = sorted(values)
        try:
            self.payment_heatmap_style = PaymentHeatmapStyle(
                data.get("payment_heatmap_style", self.payment_heatmap_style))
        except ValueError:
            pass
        self.payment_budget_warn = float(data.get("payment_budget_warn", self.payment_budget_warn))
        self.payment_import_reminder = bool(
            data.get("payment_import_reminder", self.payment_import_reminder))
        self.payment_filters_open = bool(
            data.get("payment_filters_open", self.payment_filters_open))
        self.payment_import_seen = str(data.get("payment_import_seen", ""))
        self.payment_dds_notice_hidden = bool(data.get("payment_dds_notice_hidden", False))
        self.payment_local_base = bool(data.get("payment_local_base", False))
        # Отсутствие ключа и пустая строка — разные вещи: ключа нет у того, кто
        # ещё не входил, и ему подставляется общий адрес; пустую строку
        # записывает тот, кто сознательно ушёл на локальную базу.
        self.payment_server = str(data.get("payment_server", self.payment_server))
        self.payment_login = str(data.get("payment_login", ""))
        self.marking_thumbprint = str(data.get("marking_thumbprint", ""))
        # Неизвестное значение читается как песочница: в бою цена ошибки не
        # нулевая, и подставлять его по испорченному файлу настроек нельзя.
        contour = str(data.get("marking_contour", self.marking_contour))
        self.marking_contour = contour if contour == "production" else "sandbox"
        self.marking_inn = str(data.get("marking_inn", ""))
        self.marking_organisation = str(data.get("marking_organisation", ""))
        self.marking_organisations = [
            {"inn": inn, "name": str(item.get("name") or "")}
            for item in (data.get("marking_organisations") or [])
            if isinstance(item, dict) and (inn := str(item.get("inn") or "").strip())
        ]
        self.marking_reconcile_sound = bool(
            data.get("marking_reconcile_sound", self.marking_reconcile_sound))
        soon = data.get("marking_expiry_soon_days")
        # Порог — число дней; всё остальное в файле настроек читается как «не задан».
        if isinstance(soon, int) and not isinstance(soon, bool) and 1 <= soon <= 3650:
            self.marking_expiry_soon_days = soon
        years = data.get("marking_shelf_years")
        if isinstance(years, int) and not isinstance(years, bool) and 1 <= years <= 30:
            self.marking_shelf_years = years
        brands = data.get("marking_shelf_brands")
        if isinstance(brands, dict):
            self.marking_shelf_brands = {
                str(name): int(value) for name, value in brands.items()
                if isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= 30
            }
        self.marking_onec_catalog = str(data.get("marking_onec_catalog", ""))
        self.marking_onec_links = {
            key: {"code": str(item.get("code") or ""),
                  "feature": str(item.get("feature") or ""),
                  "name": str(item.get("name") or "")}
            for key, item in (data.get("marking_onec_links") or {}).items()
            if isinstance(item, dict) and item.get("code")
        }
        self.marking_sale_seller = _strings(data.get("marking_sale_seller"))
        self.marking_sale_buyers = _string_tables(data.get("marking_sale_buyers"))
        self.marking_sale_items = _string_tables(data.get("marking_sale_items"))
        self.marking_places = _string_tables(data.get("marking_places"))
        self.vpn_enabled = bool(data.get("vpn_enabled", False))
        self.vpn_server = str(data.get("vpn_server", ""))
        self.ai_consent = bool(data.get("ai_consent", False))
        self.tray_on_close = bool(data.get("tray_on_close", self.tray_on_close))
        self.keep_tray_icon = data.get("keep_tray_icon") is True
        self.start_in_tray = data.get("start_in_tray") is True
        for name in ("restock_target", "restock_low", "restock_high"):
            try:
                value = float(data.get(name, getattr(self, name)))
            except (TypeError, ValueError):
                continue
            if value > 0:
                setattr(self, name, value)
        self.mail_address = str(data.get("mail_address", "")).strip()
        self.mail_sender_name = str(data.get("mail_sender_name", "")).strip()
        self.mail_recent_to = [p for p in data.get("mail_recent_to", []) if isinstance(p, str)]

    def _as_dict(self) -> dict[str, Any]:
        return {
            "search": {
                "roles": sorted(r.value for r in self.search.roles),
                "weights": {r.value: w for r, w in self.search.weights.items() if w != DEFAULT_WEIGHTS.get(r)},
                "fuzzy_enabled": self.search.fuzzy_enabled,
                "fuzzy_threshold": self.search.fuzzy_threshold,
                "min_score": self.search.min_score,
            },
            "match": {
                "enforce_volume": self.match.enforce_volume,
                "volume_tolerance": self.match.volume_tolerance,
                "fuzzy_threshold": self.match.fuzzy_threshold,
                "auto_accept": self.match.auto_accept,
            },
            "fill_roles": [r.value for r in self.fill_roles],
            "overwrite_filled": self.overwrite_filled,
            "recent_source": self.recent_source,
            "recent_target": self.recent_target,
            "extra_sources": self.extra_sources,
            "recent_order_source": self.recent_order_source,
            "recent_order_target": self.recent_order_target,
            "order_sheets": self.order_sheets,
            "order_aliases": [alias.as_dict() for alias in self.order_aliases.items],
            "price_match": {
                "use_article": self.price_match.use_article,
                "use_ean": self.price_match.use_ean,
                "use_sku": self.price_match.use_sku,
                "use_name": self.price_match.use_name,
                "use_fuzzy": self.price_match.use_fuzzy,
                "ignore_case": self.price_match.ignore_case,
                "ignore_spaces": self.price_match.ignore_spaces,
                "ignore_symbols": self.price_match.ignore_symbols,
                "min_score": self.price_match.min_score,
                "separators": self.price_match.separators,
                "modifier_separators": self.price_match.modifier_separators,
            },
            "price_skip_unchanged": self.price_skip_unchanged,
            "recent_price_template": self.recent_price_template,
            "recent_price_supplier": self.recent_price_supplier,
            "price_sheets": self.price_sheets,
            "supplier_profiles": [p.as_dict() for p in self.supplier_profiles.items],
            "window_geometry": self.window_geometry,
            "dark_mode": self.dark_mode,
            "window_state": self.window_state,
            "splitter_sizes": self.splitter_sizes,
            "sidebar_collapsed": self.sidebar_collapsed,
            "column_overrides": {
                path: {str(index): role.value for index, role in mapping.items()}
                for path, mapping in self.column_overrides.items()
            },
            "update_check_auto": self.update_check_auto,
            "update_download_auto": self.update_download_auto,
            "update_show_changelog": self.update_show_changelog,
            "update_skip_version": self.update_skip_version,
            "update_remind_after": self.update_remind_after,
            "seen_version": self.seen_version,
            "snapshots_enabled": self.snapshots_enabled,
            "recent_payment_import": self.recent_payment_import,
            "payment_levels": self.payment_levels,
            "payment_heatmap_style": self.payment_heatmap_style.value,
            "payment_budget_warn": self.payment_budget_warn,
            "payment_import_reminder": self.payment_import_reminder,
            "payment_filters_open": self.payment_filters_open,
            "payment_import_seen": self.payment_import_seen,
            "payment_dds_notice_hidden": self.payment_dds_notice_hidden,
            "payment_local_base": self.payment_local_base,
            "payment_server": self.payment_server,
            "payment_login": self.payment_login,
            "marking_thumbprint": self.marking_thumbprint,
            "marking_contour": self.marking_contour,
            "marking_inn": self.marking_inn,
            "marking_organisation": self.marking_organisation,
            "marking_organisations": self.marking_organisations,
            "marking_reconcile_sound": self.marking_reconcile_sound,
            "marking_expiry_soon_days": self.marking_expiry_soon_days,
            "marking_shelf_years": self.marking_shelf_years,
            "marking_shelf_brands": self.marking_shelf_brands,
            "marking_onec_catalog": self.marking_onec_catalog,
            "marking_onec_links": self.marking_onec_links,
            "marking_sale_seller": self.marking_sale_seller,
            "marking_sale_buyers": self.marking_sale_buyers,
            "marking_sale_items": self.marking_sale_items,
            "marking_places": self.marking_places,
            "vpn_enabled": self.vpn_enabled,
            "vpn_server": self.vpn_server,
            "ai_consent": self.ai_consent,
            "tray_on_close": self.tray_on_close,
            "keep_tray_icon": self.keep_tray_icon,
            "start_in_tray": self.start_in_tray,
            "restock_target": self.restock_target,
            "restock_low": self.restock_low,
            "restock_high": self.restock_high,
            "mail_address": self.mail_address,
            "mail_sender_name": self.mail_sender_name,
            "mail_recent_to": self.mail_recent_to,
        }

    def remember_payment_import(self, path: str) -> None:
        _remember(self.recent_payment_import, path)


def _remember(recent: list[str], path: str) -> None:
    if path in recent:
        recent.remove(path)
    recent.insert(0, path)
    del recent[MAX_RECENT:]


def _strings(value: object) -> dict[str, str]:
    """Словарь «имя → строка» из файла настроек; чужое отбрасывается."""
    if not isinstance(value, dict):
        return {}
    return {str(key): str(item) for key, item in value.items()
            if isinstance(item, (str, int, float)) and not isinstance(item, bool)}


def _string_tables(value: object) -> dict[str, dict[str, str]]:
    """«Ключ → словарь строк» — покупатели по ИНН, товары по GTIN."""
    if not isinstance(value, dict):
        return {}
    return {str(key): _strings(item) for key, item in value.items()
            if isinstance(item, dict)}


def _role(value: object) -> FieldRole | None:
    """Роль из чего угодно: самой роли, её значения или строки из файла настроек.

    Готовую роль нужно проверять первой: начиная с Python 3.11 `str()` от
    члена перечисления даёт «FieldRole.PRICE», а не «price», и разбор такого
    текста молча вернул бы None — роль потерялась бы без единого сообщения.
    """
    if isinstance(value, FieldRole):
        return value
    try:
        return FieldRole(str(value))
    except ValueError:
        return None


def default_search_roles() -> set[FieldRole]:
    return set(DEFAULT_SEARCH_ROLES)
