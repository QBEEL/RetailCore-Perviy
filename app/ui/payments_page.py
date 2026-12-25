"""Оплаты поставщикам: календарь, таблица, аналитика, бюджет.

Одна страница с четырьмя подвкладками, а не четыре вкладки в боковом меню:
верхний уровень навигации должен оставаться читаемым, а все четыре вида работают
с одной и той же выборкой.

Выборка одна намеренно. Если бы таблица и дашборд фильтровались по отдельности,
цифры на них расходились бы, и объяснить это пользователю было бы нечем.
"""
from __future__ import annotations

import calendar
import os
import random
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from enum import Enum, auto
from functools import wraps
from time import monotonic
from typing import Any, Callable, ParamSpec, TypeVar

from PySide6.QtCore import QItemSelection, QItemSelectionModel, QTimer, Qt, Signal
from PySide6.QtGui import QAction, QColor, QKeySequence
from PySide6.QtWidgets import (
    QFileDialog,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSplitter,
    QStackedLayout,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..core.payments import (
    Budget,
    BudgetUse,
    Day,
    Filter,
    LEVEL_PRESETS,
    MONTHS,
    PLAN_DEVIATION_LIMIT,
    Payment,
    PaymentOrigin,
    PaymentStatus,
    PlanFact,
    STATUS_ORDER,
    Stats,
    SuggestionKind,
    analytics,
    dds,
    planning,
    replacement,
    service,
    transport,
)
from ..core.payments.directions import (
    NO_DIRECTION,
    OPERATION_DIRECTIONS,
    RESPONSIBLE_DIRECTIONS,
    by_direction,
)
# Источник оплат выбирается на каждом вызове: общая база, если выполнен вход,
# иначе своя локальная. Имя `store` оставлено прежним — вызовов по нему
# полтора десятка, и переименование ничего бы не дало.
from ..core.payments import data as store
from ..core.payments.live import Changes, Cursor
from ..core.settings import AppSettings
from ..core.suppliers import directory
from ..core.workbook import write_sheet
from . import icons
from .tasks import run_task
from .theme import Metrics, Palette
from .widgets import marks
from .widgets.calendar_grid import (
    DayPaymentList,
    LevelLegend,
    MonthGrid,
    ROLE_PAYMENT_ID,
    money,
    payments_count,
)
from .widgets.charts import ChartBox
from .widgets.common import Card, Divider, Hint, SectionTitle, Subtitle, Title
from .widgets.inputs import DecimalInput, SearchSelect, SelectBox
from .widgets.notice_dialog import NoticeDialog
from .widgets.payment_dialogs import (
    STATUS_COLORS,
    BudgetDialog,
    BulkEditDialog,
    DateInput,
    DuplicatesDialog,
    ImportDialog,
    PaymentDialog,
    RecipientLinkDialog,
)
from .widgets.login_dialog import ensure_session
from .widgets.payments_game import OrderGame
from .widgets.plan_dialogs import PlanImportDialog, PlanTemplateDialog
from .widgets.table import ROLE_PAYLOAD, Column, DataTable
from .widgets.toast import ToastKind

Notify = Callable[[str, ToastKind], None]
METADATA_TTL = 30.0
MAINTENANCE_RETRY_MS = 5000


@dataclass(frozen=True)
class PaymentMetadata:
    known: dict[str, list[str]]
    budgets: list[Budget]
    total: int
    unlinked: int
    loaded_at: float
    day: date
    direction_data: tuple[list, dict] | None = None
    last_import_date: date | None = None


@dataclass(frozen=True)
class PaymentData:
    rows: list[Payment]
    metadata: PaymentMetadata
    overdue: int = 0
    cursor: Cursor | None = None


@dataclass(frozen=True)
class PaymentDelta:
    changes: Changes
    metadata: PaymentMetadata | None = None


class PaymentsUnavailable(Enum):
    MAINTENANCE = auto()
    CONNECTION = auto()


def _source_key() -> tuple:
    """Кэш и ответы принадлежат одной базе и одной сессии входа."""
    account = transport.session
    return (store.backend(), account.base_url, account.token, account.login,
            account.user_id, account.is_admin, account.responsible,
            account.denied_pages, account.directions)


def _source_error_is_current(source: tuple) -> bool:
    current = _source_key()
    # При 401 transport очищает сессию ещё до доставки ошибки в интерфейс.
    return source == current or (
        source[1] == current[1] and bool(source[2]) and not current[2])


def _expected_versions(backend: Any, rows: list[Payment]) -> dict:
    if (getattr(backend, "version_for", None) is not None
            and all(row.sync_revision is not None for row in rows)):
        return {"expected_revisions": {row.id: row.sync_revision for row in rows}}
    return {}


class PaymentsPage(QWidget):
    """Страница оплат."""

    def __init__(
        self,
        settings: AppSettings,
        notify: Notify,
        parent: QWidget | None = None,
        show_supplier: Callable[[int], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self.settings = settings
        self.notify = notify
        self._show_supplier = show_supplier
        self.rows: list[Payment] = []
        self.stats = Stats()
        self._known: dict[str, list[str]] = {}
        self._budgets: dict[tuple[int, int], Budget] = {}
        # Сколько оплат в базе всего — из последнего полного чтения. Перенос
        # это число не меняет, и спрашивать его у сервера заново незачем.
        self._total = 0
        # Вкладки, которым нужна пересборка. Считается открытая, остальные
        # ждут перехода на них: см. _refresh_views.
        self._stale: set[int] = set()
        self.selected_day: date | None = None
        today = date.today()
        self.year, self.month = today.year, today.month
        self._loaded = False
        self._reload_seq = 0
        self._loading = False
        self._move_pending = False
        self._reload_pending: bool | None = None
        self._metadata: PaymentMetadata | None = None
        self._metadata_source: tuple | None = None
        self._sync_cursor: Cursor | None = None
        self._poll_inflight = False
        self._poll_delay = 2000
        self._maintenance_server: str | None = None
        self._poll_timer = QTimer(self)
        self._poll_timer.setSingleShot(True)
        self._poll_timer.timeout.connect(self._poll_changes)

        self._screen = QStackedLayout(self)
        self._content = QWidget(self)
        self._screen.addWidget(self._content)
        self._game = OrderGame(self)
        self._game.retry_requested.connect(self.reload)
        self._screen.addWidget(self._game)
        root = QVBoxLayout(self._content)
        root.setContentsMargins(Metrics.PAD + 8, Metrics.PAD + 4, Metrics.PAD + 8, Metrics.PAD)
        root.setSpacing(Metrics.GAP)

        head = QHBoxLayout()
        titles = QVBoxLayout()
        titles.setSpacing(2)
        titles.addWidget(Title("Оплаты поставщикам", self))
        self.subtitle = Subtitle("История оплат, календарь, бюджет и планирование", self)
        titles.addWidget(self.subtitle)
        self.import_date_label = Subtitle("", self)
        self.import_date_label.setToolTip(
            "Дата завершения последней загрузки выгрузки 1С в открытую базу оплат")
        self.import_date_label.hide()
        titles.addWidget(self.import_date_label)
        head.addLayout(titles, 1)

        self.import_button = QPushButton("Импорт из 1С", self)
        self.import_button.setIcon(icons.icon("open"))
        self.import_button.clicked.connect(self.run_import)
        head.addWidget(self.import_button)

        self.link_button = QPushButton("Привязать получателей", self)
        self.link_button.setIcon(icons.icon("link"))
        self.link_button.clicked.connect(self.link_recipients)
        head.addWidget(self.link_button)

        # Только администратору: отмена оплат затрагивает весь отдел. Видимость
        # обновляется при каждом чтении данных — вход выполняется уже после
        # того, как окно построено.
        self.duplicates_button = QPushButton("Проверить дубли", self)
        self.duplicates_button.setIcon(icons.icon("columns"))
        self.duplicates_button.setToolTip(
            "Найти оплаты, внесённые вручную и уже заведённые в 1С, — в том числе "
            "счета, разбитые на части, и сдвиг даты на день-два")
        self.duplicates_button.clicked.connect(self.check_duplicates)
        self.duplicates_button.setVisible(self._may_check_duplicates())
        head.addWidget(self.duplicates_button)

        # Две команды одного сценария под одной кнопкой: план из Excel
        # начинается с выдачи шаблона и заканчивается его загрузкой, и держать
        # их порознь в шапке означало бы пять кнопок в ряд.
        # Обычная кнопка с меню, а не QToolButton: тема оформляет QPushButton,
        # и панель инструментов посреди ряда кнопок выделялась бы чужим видом.
        # Стрелка — знаком в подписи: системный указатель меню тема не рисует.
        self.plan_button = QPushButton("План из Excel  ⌄", self)
        self.plan_button.setIcon(icons.icon("file"))
        plan_menu = QMenu(self.plan_button)
        plan_menu.addAction("Шаблон для менеджера…", self.plan_template)
        plan_menu.addAction("Загрузить заполненный план…", self.load_plan)
        self.plan_button.setMenu(plan_menu)
        head.addWidget(self.plan_button)

        self.new_button = QPushButton("Новая оплата", self)
        self.new_button.setObjectName("Primary")
        self.new_button.setIcon(icons.icon("card"))
        self.new_button.clicked.connect(self.create_payment)
        head.addWidget(self.new_button)
        root.addLayout(head)

        self.progress = QProgressBar(self)
        self.progress.setRange(0, 0)
        self.progress.setVisible(False)
        root.addWidget(self.progress)

        # Панель отбора строится до вкладок: `current_filter` читает её поля, а
        # вкладки при сборке уже просят перечитать выборку.
        self.filters = self._filters_panel()
        root.addWidget(self.filters)

        self.tabs = QTabWidget(self)
        self.tabs.setDocumentMode(True)
        self.tabs.addTab(self._calendar_tab(), "Календарь")
        self.tabs.addTab(self._table_tab(), "Таблица")
        self.tabs.addTab(self._dashboard_tab(), "Аналитика")
        self.tabs.addTab(self._plan_fact_tab(), "Исполнение плана")
        self.tabs.addTab(self._budget_tab(), "Бюджет")
        self.tabs.currentChanged.connect(self._tab_changed)
        root.addWidget(self.tabs, 1)

        self.empty = Hint(
            "Оплат пока нет. Нажмите «Импорт из 1С» и выберите выгрузку "
            "«Оплата поставщикам» — история загрузится целиком.", self)
        root.addWidget(self.empty)

    # =========================================================================
    # Отбор
    # =========================================================================

    def _filters_panel(self) -> QWidget:
        """Условия отбора — одни на весь раздел.

        Панель стоит над вкладками, а не внутри таблицы, потому что выборка у
        календаря, аналитики, исполнения плана и бюджета общая: фильтр, спрятанный
        в одну вкладку, молча менял бы данные на остальных четырёх.

        Свернуть её можно: сетке календаря эти полтораста точек по высоте
        нужнее, чем отбор, который меняют раз в день. Свёрнутая панель обязана
        говорить, что отбор задан, — иначе неполный календарь не отличить от
        пустого месяца.
        """
        panel = QWidget(self)
        outer = QVBoxLayout(panel)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(4)

        head = QHBoxLayout()
        head.setSpacing(8)
        self.filters_toggle = QPushButton("Фильтры", panel)
        self.filters_toggle.setObjectName("Ghost")
        self.filters_toggle.setIcon(icons.icon("filter"))
        self.filters_toggle.setCheckable(True)
        self.filters_toggle.setChecked(self.settings.payment_filters_open)
        self.filters_toggle.toggled.connect(self._toggle_filters)
        head.addWidget(self.filters_toggle)

        self.filters_summary = Hint("", panel)
        # Без переноса: подпись стоит в одну строку с кнопкой, и второй ряд
        # раздвигал бы свёрнутую панель ровно в той высоте, ради которой её и
        # сворачивают.
        self.filters_summary.setWordWrap(False)
        head.addWidget(self.filters_summary)
        head.addStretch(1)
        outer.addLayout(head)

        self.filters_body = QWidget(panel)
        body = QVBoxLayout(self.filters_body)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(8)

        first = QHBoxLayout()
        first.setSpacing(8)
        # Направление первым: это самый крупный разрез, и календарь с бюджетом
        # чаще всего смотрят по своему отделу. Список наполняется с сервера
        # после входа — см. `_load_directions`.
        self.direction_filter = SelectBox(self.filters_body)
        self.direction_filter.addItem("Все направления", "")
        self.direction_filter.setMinimumWidth(170)
        self.direction_filter.setEnabled(False)
        self.direction_filter.setToolTip("Направления доступны после входа в общую базу")
        first.addWidget(self.direction_filter)

        self.status_filter = SelectBox(self.filters_body)
        self.status_filter.addItem("Все статусы", "")
        for status in STATUS_ORDER:
            self.status_filter.addItem(status.title, status.value)
        first.addWidget(self.status_filter)

        self.period_filter = SelectBox(self.filters_body)
        for label, days in (
            ("Всё время", 0), ("Текущий месяц", -1), ("30 дней", 30),
            ("90 дней", 90), ("Год", 365), ("Будущие", -2),
        ):
            self.period_filter.addItem(label, days)
        first.addWidget(self.period_filter)

        # Источник отделяет присланный менеджером план от выгрузки 1С: в
        # таблице они лежат вперемешку и на глаз не различаются.
        self.origin_filter = SelectBox(self.filters_body)
        self.origin_filter.addItem("Все источники", "")
        for origin in PaymentOrigin:
            self.origin_filter.addItem(origin.title, origin.value)
        self.origin_filter.setMinimumWidth(170)
        first.addWidget(self.origin_filter)

        # Отбор по одному поставщику. Поиск в таблице ловит и похожие названия —
        # список нужен, когда требуется ровно один и без соседей.
        self.supplier_filter = SelectBox(self.filters_body)
        self.supplier_filter.addItem("Все поставщики", "")
        self.supplier_filter.setMinimumWidth(230)
        first.addWidget(self.supplier_filter)

        self.responsible_filter = SelectBox(self.filters_body)
        self.responsible_filter.addItem("Все ответственные", "")
        self.responsible_filter.setMinimumWidth(205)
        first.addWidget(self.responsible_filter)

        self.operation_filter = SelectBox(self.filters_body)
        self.operation_filter.addItem("Все операции", "")
        self.operation_filter.setMinimumWidth(170)
        first.addWidget(self.operation_filter)
        first.addStretch(1)
        body.addLayout(first)

        second = QHBoxLayout()
        second.setSpacing(8)
        # Статья ДДС — с поиском: в справочнике больше ста статей, и искать
        # нужную по списку глазами дольше, чем набрать пару слов.
        self.dds_filter = SearchSelect(self.filters_body)
        self.dds_filter.addItem("Все статьи ДДС", "")
        self.dds_filter.setMinimumWidth(300)
        self.dds_filter.setToolTip("Отбор по статье ДДС. Начните вводить слова из названия")
        second.addWidget(self.dds_filter)
        second.addSpacing(Metrics.GAP)
        second.addWidget(QLabel("Сумма от", self.filters_body))
        self.amount_from = DecimalInput(self.filters_body)
        self.amount_to = DecimalInput(self.filters_body)
        for field in (self.amount_from, self.amount_to):
            field.setRange(0.0, 1_000_000_000.0)
            field.setDecimals(0)
            field.setGroupSeparatorShown(True)
            field.setMaximumWidth(140)
        second.addWidget(self.amount_from)
        second.addWidget(QLabel("до", self.filters_body))
        second.addWidget(self.amount_to)

        second.addSpacing(Metrics.GAP)
        second.addWidget(QLabel("Даты с", self.filters_body))
        self.date_from = DateInput(self.filters_body)
        second.addWidget(self.date_from)
        second.addWidget(QLabel("по", self.filters_body))
        self.date_to = DateInput(self.filters_body)
        second.addWidget(self.date_to)
        for field in (self.date_from, self.date_to):
            field.editingFinished.connect(self._dates_changed)

        second.addSpacing(Metrics.GAP)
        apply_button = QPushButton("Применить", self.filters_body)
        apply_button.clicked.connect(self.reload)
        second.addWidget(apply_button)
        reset = QPushButton("Сбросить", self.filters_body)
        reset.setObjectName("Ghost")
        reset.setIcon(icons.icon("reset"))
        reset.clicked.connect(self.reset_filters)
        second.addWidget(reset)
        second.addStretch(1)
        body.addLayout(second)

        outer.addWidget(self.filters_body)
        # Подписка на перезагрузку — после наполнения списков, иначе
        # `addItem` на пустом списке дёрнул бы её на этапе сборки окна.
        for box in self._filter_boxes():
            box.currentIndexChanged.connect(lambda _index: self.reload(force=False))
        self.filters_body.setVisible(self.settings.payment_filters_open)
        self._refresh_filters_summary()
        return panel

    def _filter_boxes(self) -> tuple[SelectBox, ...]:
        return (
            self.direction_filter,
            self.status_filter, self.period_filter, self.origin_filter,
            self.supplier_filter, self.responsible_filter, self.operation_filter,
            self.dds_filter,
        )

    def _toggle_filters(self, opened: bool) -> None:
        self.filters_body.setVisible(opened)
        self.settings.payment_filters_open = opened
        self.settings.save()

    def _refresh_filters_summary(self) -> None:
        """Строка рядом с кнопкой: что именно отобрано.

        Нужна прежде всего свёрнутой панели. Без неё отфильтрованный календарь
        выглядит как месяц, в котором почти ничего не запланировано.
        """
        names: list[str] = []
        for box, label in (
            (self.direction_filter, "направление"),
            (self.status_filter, "статус"), (self.origin_filter, "источник"),
            (self.supplier_filter, "поставщик"), (self.responsible_filter, "ответственный"),
            (self.operation_filter, "операция"), (self.dds_filter, "статья ДДС"),
        ):
            if box.currentData():
                names.append(f"{label}: {box.currentText()}")
        if self.date_from.value() or self.date_to.value():
            names.append("свои даты")
        elif self.period_filter.currentIndex() > 0:
            names.append(f"период: {self.period_filter.currentText()}")
        if float(self.amount_from.value()) or float(self.amount_to.value()):
            names.append("сумма")
        self.filters_summary.setText(
            "отбор: " + " · ".join(names) if names else "отбор не задан")

    # =========================================================================
    # Календарь
    # =========================================================================

    def _calendar_tab(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, Metrics.GAP, 0, 0)
        layout.setSpacing(Metrics.GAP)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        previous = QPushButton("‹", page)
        previous.setObjectName("Ghost")
        previous.setFixedWidth(34)
        previous.clicked.connect(lambda: self.shift_month(-1))
        bar.addWidget(previous)

        self.month_label = QLabel("", page)
        self.month_label.setObjectName("SectionTitle")
        self.month_label.setMinimumWidth(170)
        bar.addWidget(self.month_label)

        forward = QPushButton("›", page)
        forward.setObjectName("Ghost")
        forward.setFixedWidth(34)
        forward.clicked.connect(lambda: self.shift_month(1))
        bar.addWidget(forward)

        today_button = QPushButton("Сегодня", page)
        today_button.setObjectName("Ghost")
        today_button.clicked.connect(self.show_today)
        bar.addWidget(today_button)

        bar.addSpacing(Metrics.GAP)
        self.legend = LevelLegend(page)
        bar.addWidget(self.legend)
        bar.addStretch(1)

        self.month_summary = QLabel("", page)
        self.month_summary.setObjectName("Hint")
        bar.addWidget(self.month_summary)
        layout.addLayout(bar)

        split = QSplitter(Qt.Orientation.Horizontal, page)
        self.grid = MonthGrid(split)
        self.grid.day_clicked.connect(self.show_day)
        self.grid.payments_moved.connect(self.move_payments)
        split.addWidget(self.grid)

        side = Card(split)
        body = side.body()
        self.day_title = SectionTitle("Выберите день", side)
        body.addWidget(self.day_title)
        self.day_summary = Hint("", side)
        body.addWidget(self.day_summary)
        body.addWidget(Divider(side))
        self.day_list = DayPaymentList(side)
        self.day_list.itemDoubleClicked.connect(self._open_from_day)
        body.addWidget(self.day_list, 1)
        body.addWidget(Hint(
            "Выделите оплаты (Ctrl или Shift) и перетащите их на другой день "
            "календаря; клетка целиком переносит весь день.", side))
        self.day_list.itemSelectionChanged.connect(self._day_selection_changed)

        day_buttons = QHBoxLayout()
        day_buttons.setSpacing(8)
        self.day_add = QPushButton("Оплата на этот день", side)
        self.day_add.setIcon(icons.icon("card"))
        self.day_add.setEnabled(False)
        self.day_add.clicked.connect(self._create_on_day)
        day_buttons.addWidget(self.day_add, 1)

        self.day_delete = QPushButton("Удалить", side)
        self.day_delete.setObjectName("Danger")
        self.day_delete.setIcon(icons.icon("trash"))
        self.day_delete.setEnabled(False)
        self.day_delete.clicked.connect(self.delete_from_day)
        day_buttons.addWidget(self.day_delete)
        body.addLayout(day_buttons)

        # Delete на списке — то же самое действие: удалять из списка клавишей
        # привычнее, чем искать кнопку, а подтверждение защищает от промаха.
        remove = QAction("Удалить", self.day_list)
        remove.setShortcut(QKeySequence.StandardKey.Delete)
        remove.setShortcutContext(Qt.ShortcutContext.WidgetShortcut)
        remove.triggered.connect(self.delete_from_day)
        self.day_list.addAction(remove)
        split.addWidget(side)
        split.setSizes([760, 340])
        layout.addWidget(split, 1)

        self.budget_line = Hint("", page)
        layout.addWidget(self.budget_line)
        return page

    def shift_month(self, step: int) -> None:
        month = self.month + step
        year = self.year + (month - 1) // 12
        self.month = (month - 1) % 12 + 1
        self.year = year
        self.refresh_calendar()
        self.refresh_plan_fact()

    def show_today(self) -> None:
        today = date.today()
        self.year, self.month = today.year, today.month
        self.refresh_calendar()
        self.refresh_plan_fact()

    def refresh_calendar(self) -> None:
        levels = self.settings.day_levels
        days = analytics.days_of(self.rows, self.year, self.month)
        self.grid.show_month(self.year, self.month, days, levels=levels, today=date.today())
        self.legend.show_levels(levels)
        self.month_label.setText(f"{MONTHS[self.month - 1]} {self.year}")

        total = sum(day.total for day in days.values())
        count = sum(day.count for day in days.values())
        overdue = sum(day.overdue for day in days.values())
        parts = [f"платежей: {count}", f"сумма: {money(total)} ₽"]
        if overdue:
            parts.append(f"просрочено: {overdue}")
        self.month_summary.setText(" · ".join(parts))
        self._refresh_budget_line()
        if self.selected_day is not None:
            self.show_day(Day(day=self.selected_day, payments=[
                payment for payment in self.rows if payment.pay_date == self.selected_day]))

    def _refresh_budget_line(self) -> None:
        use = self._budget_use(self.year, self.month)
        if use.budget.amount <= 0:
            self.budget_line.setText(
                f"Бюджет на {MONTHS[self.month - 1].lower()} не задан — "
                "его можно установить на вкладке «Бюджет».")
            return
        colour = Palette.DANGER if use.over else (
            Palette.WARNING if use.near(self.settings.payment_budget_warn) else Palette.TEXT_MUTED)
        text = (
            f"Бюджет {money(use.budget.amount)} ₽ · использовано {money(use.total)} ₽"
            f" ({use.percent:.0f} %) · остаток {money(use.left)} ₽")
        if use.over:
            text += f"  —  превышение на {money(-use.left)} ₽"
        self.budget_line.setText(text)
        self.budget_line.setStyleSheet(f"color: {colour}; font-size: 12px;")

    def show_day(self, day: Day) -> None:
        selected = set(self.day_list.selected_ids()) if self.selected_day == day.day else set()
        self.selected_day = day.day
        self.day_add.setEnabled(True)
        self.day_delete.setEnabled(False)
        self.day_title.setText(f"{day.day:%d.%m.%Y}, {_weekday(day.day)}")
        if not day.count:
            self.day_summary.setText("оплат нет")
            self.day_list.clear()
            return
        parts = [f"платежей: {day.count}", f"сумма: {money(day.total)} ₽"]
        if day.overdue:
            parts.append(f"просрочено: {day.overdue}")
        self.day_summary.setText(" · ".join(parts))
        self.day_list.clear()
        for payment in day.payments:
            text = (f"{money(payment.amount)} ₽   {payment.title}\n{payment.status.title}"
                    + (f" · {payment.responsible}" if payment.responsible else ""))
            if payment.amount_changed:
                # Отдельной строкой: сумма, которую поменяли руками или заменила
                # выгрузка 1С, — повод присмотреться, и прятать её в конец
                # второй строки не стоит.
                origin = "заменена из 1С" if payment.amount_by_import else "изменена"
                text += f"\n• сумма {origin}: {payment.amount_change_text}"
            if payment.unplanned:
                text += "\n• не было запланировано"
            if payment.instead_of:
                text += f"\n• вместо: {payment.instead_of}"
            note = marks.note_of(payment.dds_item)
            if note:
                # Метка статьи — отдельной строкой, как пометка о сумме: цвет
                # на кружке без подписи не расшифровывается.
                text += f"\n● {note}"
            item = QListWidgetItem(text)
            item.setForeground(QColor(STATUS_COLORS[payment.status]))
            if color := marks.color_of(payment.dds_item):
                # Только подсветка: значок делал строку выше соседних и был
                # крупнее точек в клетке календаря.
                item.setBackground(marks.tint(color))
            self.day_list.addItem(self.day_list.mark(item, payment))
            if payment.id in selected:
                item.setSelected(True)

    def _day_selection_changed(self) -> None:
        count = len(self.day_list.selected_ids(movable_only=False))
        self.day_delete.setEnabled(count > 0)
        self.day_delete.setText(f"Удалить ({count})" if count else "Удалить")

    def delete_from_day(self) -> None:
        """Удаление выбранных оплат прямо из календаря.

        `movable_only=False`, в отличие от переноса: оплаченное перетаскивать
        на другую дату нельзя, а удалять — можно, как и в таблице. Ошибочно
        занесённый платёж остаётся ошибкой и после того, как ему проставили
        статус «Оплачено».
        """
        chosen = set(self.day_list.selected_ids(movable_only=False))
        self.delete_payments([p for p in self.rows if p.id in chosen])

    def _open_from_day(self, item: QListWidgetItem) -> None:
        payment_id = int(item.data(ROLE_PAYMENT_ID) or 0)
        if payment := next((p for p in self.rows if p.id == payment_id), None):
            self.open_payment(payment)

    def _create_on_day(self) -> None:
        self.create_payment(pay_date=self.selected_day or date.today())

    def move_payments(self, ids: list[int], day: date, whole_day: bool = False) -> None:
        """Перенос перетаскиванием: одна оплата, несколько выбранных или день.

        Переносится только неоплаченное. Оплаченное и отменённое из выделения
        молча пропускается: человек тянет строки пачкой и не обязан помнить
        статус каждой, а останавливать перенос всей пачки из-за одной такой
        строки — заставлять его разбирать выделение вручную.
        """
        if not self._source_ready():
            return
        if self._move_pending:
            self.notify("Предыдущий перенос ещё сохраняется", ToastKind.INFO)
            return
        selected_ids = set(ids)
        chosen = {payment.id: payment for payment in self.rows if payment.id in selected_ids}
        movable = [p for p in chosen.values() if p.status.open and p.pay_date != day]
        # Чужие отсеиваются здесь, до отправки, а не сервером после неё. Право
        # считает всё равно он и присылает готовым с каждой записью — но зная
        # заранее, что уйдёт, мы знаем и что изменилось, и можем поправить эти
        # строки у себя вместо повторного чтения всей базы.
        mine = [p for p in movable if store.may_edit(p)]
        if not movable:
            if chosen:
                self.notify(
                    "Переносить нечего: оплачено, отменено или уже на этом дне",
                    ToastKind.WARNING)
            return
        if not mine:
            self.notify("Перенести нечего: все выделенные оплаты чужие",
                        ToastKind.WARNING)
            return
        if whole_day and len(movable) > 1 and not self._confirm_day_move(movable, day):
            return
        source = _source_key()
        self._reload_seq += 1  # Старое чтение не должно вернуть карточку назад.
        self._poll_timer.stop()
        self._poll_inflight = False
        self._reload_pending = False if self._loading else None
        self._loading = False
        self._move_pending = True

        def completed(changed: int) -> None:
            pending = self._end_move()
            if source != _source_key():
                self.reload()
                return
            self._finish_move(changed, mine, day, len(movable) - len(mine))
            if pending is not None and (changed == len(mine) or not changed):
                self.reload(force=pending)
            else:
                self._schedule_poll(0)

        def failed(message: str) -> None:
            pending = self._end_move()
            if _source_error_is_current(source):
                self.notify(message, ToastKind.ERROR)
            if pending is not None or source != _source_key():
                self.reload()
            else:
                self._schedule_poll(0)

        backend = source[0]
        if store.online():
            self.progress.setVisible(True)
            self.grid.setEnabled(False)
            self.day_list.setEnabled(False)
            run_task(
                backend.update_many, [p.id for p in mine],
                status=PaymentStatus.MOVED, pay_date=day,
                on_result=completed, on_error=failed, **_expected_versions(backend, mine))
        else:
            # SQLite на этом компьютере не требует ожидания сети.
            try:
                changed = backend.update_many(
                    [p.id for p in mine], status=PaymentStatus.MOVED, pay_date=day)
            except (ValueError, transport.ServerError) as failure:
                failed(str(failure))
            else:
                completed(changed)

    def _end_move(self) -> bool | None:
        self._move_pending = False
        self.progress.setVisible(False)
        self.grid.setEnabled(True)
        self.day_list.setEnabled(True)
        pending = self._reload_pending
        self._reload_pending = None
        return pending

    def _finish_move(self, changed: int, mine: list[Payment], day: date, skipped: int) -> None:
        if not changed:
            self.notify("Перенести не удалось: оплаты не изменились", ToastKind.WARNING)
            return
        moved = (mine[0].title if changed == 1 and len(mine) == 1
                 else payments_count(changed))
        text = f"{moved}: перенесено на {day:%d.%m.%Y}"
        if skipped > 0:
            # Чужие пропускаются молча — иначе разница между «перенесли пять» и
            # «перенесли три» осталась бы незамеченной.
            text += f" · пропущено чужих: {skipped}"
        self.notify(text, ToastKind.SUCCESS if not skipped else ToastKind.WARNING)
        if changed != len(mine):
            # Права разошлись с тем, что прислал сервер: их могли сменить, пока
            # выборка лежала на экране. Что именно не прошло — отсюда не видно,
            # и единственный честный выход — перечитать.
            self.reload()
            return
        self._apply_move(mine, day)

    def _apply_move(self, moved: list[Payment], day: date) -> None:
        """Применяет перенос к уже прочитанным строкам, не перечитывая базу.

        Сервер записал ровно то, что здесь повторяется: дату и статус. Всё
        остальное — суммы, получатели, права — перенос не трогает, поэтому
        показанному можно верить до следующего полного чтения.
        """
        for payment in moved:
            payment.pay_date = day
            payment.status = PaymentStatus.MOVED
            version_for = getattr(store.backend(), "version_for", None)
            if version_for is not None:
                payment.sync_revision = version_for(payment.id)
        # Перенос может вывести строку из отбора — за границу периода или мимо
        # выбранного статуса. Тогда её убираем: сервер при чтении не вернул бы
        # её тоже, и оставить значило бы показывать выборку, которой нет.
        dropped = {p.id for p in moved if self._dropped_by_filter(p)}
        if dropped:
            self.rows = [p for p in self.rows if p.id not in dropped]
        self._refresh_views()
        self._update_subtitle()

    def _dropped_by_filter(self, payment: Payment) -> bool:
        """Выпала ли строка из текущего отбора после переноса.

        Проверяются только период и статус: перенос меняет ровно их. Сумма,
        получатель, ответственный и происхождение остаются прежними — как
        проходили отбор, так и проходят, и повторять здесь все его условия
        значило бы завести вторую копию правила, которая однажды разойдётся.
        """
        selection = self.current_filter()
        if selection.statuses and payment.status not in selection.statuses:
            return True
        if selection.start and (payment.pay_date is None
                                or payment.pay_date < selection.start):
            return True
        if selection.end and (payment.pay_date is None
                              or payment.pay_date > selection.end):
            return True
        return False

    def _confirm_day_move(self, movable: list[Payment], day: date) -> bool:
        """Перенос дня целиком спрашивают: клетку задевают мышью и случайно."""
        total = money(sum(payment.amount for payment in movable))
        answer = QMessageBox.question(
            self, "Перенести день",
            f"Перенести {payments_count(len(movable))} на сумму {total} ₽"
            f" с {movable[0].pay_date:%d.%m.%Y} на {day:%d.%m.%Y}?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        return answer == QMessageBox.StandardButton.Yes

    # =========================================================================
    # Таблица
    # =========================================================================

    def _table_tab(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, Metrics.GAP, 0, 0)
        layout.setSpacing(Metrics.GAP)

        # Поиск отделён от панели отбора намеренно: он не меняет выборку, а
        # сужает и подсвечивает уже показанные строки. На календарь и аналитику
        # это не влияет, и обещать обратное соседством с фильтрами не стоит.
        self.search = QLineEdit(page)
        self.search.setPlaceholderText(
            "Поиск по показанным строкам: поставщик, заявка, комментарий, ответственный")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter_table)
        layout.addWidget(self.search)

        self.table = DataTable(self._columns(), page)
        self.table.item_activated.connect(self.open_payment)
        self.table.model_.set_row_tint(_tint)
        self.table.selectionModel().selectionChanged.connect(self._selection_changed)
        layout.addWidget(self.table, 1)

        bottom = QHBoxLayout()
        self.table_summary = Hint("", page)
        bottom.addWidget(self.table_summary, 1)
        self.bulk_button = QPushButton("Изменить выделенные", page)
        self.bulk_button.setIcon(icons.icon("columns"))
        self.bulk_button.setEnabled(False)
        self.bulk_button.clicked.connect(self.bulk_edit)
        bottom.addWidget(self.bulk_button)
        self.delete_button = QPushButton("Удалить", page)
        self.delete_button.setObjectName("Danger")
        self.delete_button.setIcon(icons.icon("trash"))
        self.delete_button.setEnabled(False)
        self.delete_button.clicked.connect(self.delete_selected)
        bottom.addWidget(self.delete_button)
        export = QPushButton("Экспорт в Excel", page)
        export.setIcon(icons.icon("export"))
        export.clicked.connect(self.export)
        bottom.addWidget(export)
        layout.addLayout(bottom)
        return page

    def _columns(self) -> list[Column]:
        return [
            Column("Дата", lambda p: f"{p.pay_date:%d.%m.%Y}" if p.pay_date else "—",
                   width=96, sort_key=lambda p: p.pay_date or date.min),
            # Кружок перед поставщиком и подпись рядом — цвет и метку статьи ДДС
            # задаёт администратор; у оплат без пометки их просто нет.
            Column("Поставщик", lambda p: p.title, width=250, highlight=True,
                   icon=lambda p: _dot(p)),
            Column("Заметка", lambda p: marks.note_of(p.dds_item), width=120,
                   color=lambda p: _ink(p), tip="Метка статьи ДДС, заданная администратором"),
            # Заявка появилась в 1С, а плана на неё в приложении не было.
            Column("План", lambda p: "Не было запланировано" if p.unplanned else "",
                   width=160, color=lambda p: QColor(Palette.INFO),
                   tip="Заявку завели в 1С, а плана на неё в приложении не было"),
            # Оплату пустили на место другого поставщика — его и видно здесь.
            Column("Вместо", lambda p: p.instead_of, width=200, highlight=True,
                   color=lambda p: QColor(Palette.INFO),
                   tip="Этого поставщика оплатили на место другого"),
            Column("Сумма, ₽", lambda p: money(p.amount), width=130,
                   align=Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                   color=lambda p: QColor(Palette.WARNING) if p.amount_changed else None,
                   sort_key=lambda p: p.amount),
            # Прежняя сумма — своей колонкой: сортировкой по ней собираются
            # все поправленные оплаты разом, а подсказка ячейки показывает,
            # кто и когда правил.
            Column("Было, ₽", _before_text, width=210,
                   align=Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                   color=lambda p: QColor(Palette.WARNING),
                   sort_key=lambda p: p.amount_before if p.amount_changed else -1.0),
            # В какую сторону ушла сумма: рост — красным, снижение — зелёным.
            # Сортировка по самой разнице собирает наверху самые крупные сдвиги.
            Column("Изменение", lambda p: p.amount_direction, width=140,
                   align=Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                   color=lambda p: (QColor(Palette.DANGER if p.amount_delta > 0
                                           else Palette.SUCCESS)
                                    if p.amount_changed else None),
                   sort_key=lambda p: p.amount_delta),
            Column("Статус", lambda p: p.status.title, width=126,
                   color=lambda p: QColor(STATUS_COLORS[p.status]),
                   sort_key=lambda p: STATUS_ORDER.index(p.status)),
            Column("Заявка", lambda p: p.doc_number, width=118, highlight=True),
            Column("Дата заявки", lambda p: f"{p.request_date:%d.%m.%Y}" if p.request_date else "",
                   width=104, sort_key=lambda p: p.request_date or date.min),
            Column("Отсрочка", lambda p: _terms_text(p), width=88,
                   align=Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                   sort_key=lambda p: _terms_days(p)),
            Column("Ответственный", lambda p: p.responsible, width=170, highlight=True),
            Column("Операция", lambda p: p.operation, width=170),
            Column("Статья ДДС", lambda p: p.dds_item, width=230, highlight=True),
            Column("НДС, ₽", lambda p: money(p.vat) if p.vat else "", width=110,
                   align=Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                   sort_key=lambda p: p.vat),
            Column("Комментарий", lambda p: p.comment, width=200, highlight=True),
            Column("Документы", lambda p: _files_text(p), width=100),
            Column("Источник", lambda p: p.origin.title, width=130),
        ]

    def _filter_table(self, text: str) -> None:
        self.table.proxy.set_text(text)
        self.table.model_.set_terms([t for t in text.split() if len(t) > 1])
        self._update_table_summary()

    def _selection_changed(self) -> None:
        count = len(self.table.selected_items())
        self.bulk_button.setEnabled(count > 0)
        self.delete_button.setEnabled(count > 0)
        self.bulk_button.setText(
            f"Изменить выделенные ({count})" if count else "Изменить выделенные")

    def _update_table_summary(self) -> None:
        """Итог под таблицей. Отменённое в сумму не входит — как и во всех сводках.

        Иначе на одном экране получались бы две несходящиеся суммы: 102
        отклонённые заявки на 25 млн, посчитанные здесь и не посчитанные в
        объёме выборки.
        """
        shown = self.table.proxy.rowCount()
        payments = [
            payment for row in range(shown)
            if (payment := self.table.proxy.index(row, 0).data(ROLE_PAYLOAD)) is not None
        ]
        cancelled = [p for p in payments if p.status is PaymentStatus.CANCELLED]
        total = sum(p.amount for p in payments if p.status is not PaymentStatus.CANCELLED)
        text = f"показано {shown} из {len(self.rows)} · сумма показанных {money(total)} ₽"
        if cancelled:
            text += f" · отменённых {len(cancelled)} на {money(sum(p.amount for p in cancelled))} ₽"
        self.table_summary.setText(text)

    def _dates_changed(self) -> None:
        """Точные даты отменяют пресет периода.

        Два отбора по одной и той же дате противоречили бы друг другу, и какой
        сильнее — на глаз не определить. Поэтому заполненные поля выключают
        список периодов, а пустые возвращают его обратно.
        """
        custom = bool(self.date_from.value() or self.date_to.value())
        if custom and self.period_filter.currentIndex() != 0:
            self.period_filter.blockSignals(True)
            self.period_filter.setCurrentIndex(0)
            self.period_filter.blockSignals(False)
        self.period_filter.setEnabled(not custom)
        self._refresh_filters_summary()
        self.reload(force=False)

    def reset_filters(self) -> None:
        # Сигналы списков заглушены на время сброса: каждый из них подписан на
        # `reload`, и без этого сброс уходил бы на сервер столько раз, сколько
        # здесь списков, — ради одной и той же выборки.
        for box in self._filter_boxes():
            box.blockSignals(True)
            box.setCurrentIndex(0)
            box.blockSignals(False)
        self.search.clear()
        self.period_filter.setEnabled(True)
        self.amount_from.setValue(0)
        self.amount_to.setValue(0)
        self.date_from.set_value(None)
        self.date_to.set_value(None)
        self.reload(force=False)

    def bulk_edit(self) -> None:
        if not self._source_ready():
            return
        source = _source_key()
        selected = [p for p in self.table.selected_items() if p is not None]
        if not selected:
            return
        dialog = BulkEditDialog(len(selected), self._known.get("responsible", []), self)
        if not dialog.exec():
            return
        if source != _source_key():
            self.notify("Сеанс изменился. Откройте оплату заново.", ToastKind.WARNING)
            return
        changes = dialog.changes()
        if not changes:
            self.notify("Ничего не изменилось: все поля оставлены пустыми", ToastKind.INFO)
            return
        try:
            count = store.update_many([p.id for p in selected], **changes,
                                      **_expected_versions(store.backend(), selected))
        except transport.ServerError as failure:
            self.notify(str(failure), ToastKind.ERROR)
            self.reload()
            return
        self.notify(f"Изменено оплат: {count}", ToastKind.SUCCESS)
        self.reload()

    def delete_selected(self) -> None:
        self.delete_payments([p for p in self.table.selected_items() if p is not None])

    def delete_payments(self, payments: list[Payment]) -> None:
        """Удаление с подтверждением. Одно на таблицу и на календарь.

        Спрашивают одинаково и удаляют одинаково откуда угодно: правило «что
        можно удалить» не должно зависеть от того, на какой вкладке человек
        это делает.
        """
        if not self._source_ready():
            return
        source = _source_key()
        if not payments:
            return
        total = money(sum(payment.amount for payment in payments))
        answer = QMessageBox.question(
            self, "Удалить оплаты",
            f"Удалить {len(payments)} оплат на {total} ₽ безвозвратно?\n"
            "Импортированные записи вернутся при следующем импорте выгрузки.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes:
            return
        if source != _source_key():
            self.notify("Сеанс изменился. Выберите оплаты заново.", ToastKind.WARNING)
            return
        try:
            removed = 0
            for payment in payments:
                kwargs = ({"expected_revision": payment.sync_revision}
                          if getattr(store.backend(), "version_for", None) is not None else {})
                removed += bool(store.delete_payment(payment.id, **kwargs))
        except transport.ServerError as failure:
            self.notify(str(failure), ToastKind.ERROR)
            self.reload()
            return
        self.notify(f"Удалено оплат: {removed}", ToastKind.SUCCESS)
        self.reload()

    def export(self) -> None:
        """Выгружает показанные строки в Excel."""
        shown = [
            self.table.proxy.index(row, 0).data(ROLE_PAYLOAD)
            for row in range(self.table.proxy.rowCount())
        ]
        shown = [p for p in shown if p is not None]
        if not shown:
            self.notify("Нечего экспортировать: под фильтр не попала ни одна оплата",
                        ToastKind.WARNING)
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Сохранить таблицу оплат", "Оплаты.xlsx", "Excel (*.xlsx)")
        if not path:
            return
        titles = [column.title for column in self.table.model_.columns]
        values = [[column.getter(payment) for column in self.table.model_.columns]
                  for payment in shown]
        # Суммы выгружаются числами, иначе в Excel по ним не посчитать итог.
        numbers = {
            "Сумма, ₽": lambda p: p.amount,
            "НДС, ₽": lambda p: p.vat,
            "Было, ₽": lambda p: p.amount_before if p.amount_changed else None,
        }
        for row, payment in zip(values, shown):
            for index, title in enumerate(titles):
                if title in numbers:
                    row[index] = numbers[title](payment)
        run_task(
            write_sheet, path, "Оплаты", titles, values,
            on_result=lambda _: self.notify(
                f"Сохранено оплат: {len(shown)}", ToastKind.SUCCESS),
            on_error=lambda message: self.notify(message, ToastKind.ERROR))

    # =========================================================================
    # Аналитика
    # =========================================================================

    def _dashboard_tab(self) -> QWidget:
        page = QWidget(self)
        outer = QVBoxLayout(page)
        outer.setContentsMargins(0, Metrics.GAP, 0, 0)
        outer.setSpacing(Metrics.GAP)

        area = QScrollArea(page)
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.Shape.NoFrame)
        holder = QWidget(area)
        layout = QVBoxLayout(holder)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(Metrics.GAP)

        self.tiles: dict[str, QLabel] = {}
        tiles_card = Card(holder)
        tiles_grid = QGridLayout()
        tiles_grid.setHorizontalSpacing(Metrics.GAP + 8)
        tiles_grid.setVerticalSpacing(2)
        captions = [
            ("budget", "Бюджет месяца", Palette.TEXT_MUTED),
            ("paid", "Оплачено", Palette.SUCCESS),
            ("left", "Осталось оплатить", Palette.PRIMARY),
            ("overdue", "Просрочено", Palette.DANGER),
            ("count", "Оплат", Palette.TEXT_MUTED),
            ("average", "Средний платёж", Palette.TEXT_MUTED),
            ("biggest", "Крупнейший платёж", Palette.INFO),
            ("busiest", "Загруженный день", Palette.WARNING),
        ]
        for index, (key, label, colour) in enumerate(captions):
            value = QLabel("—", holder)
            value.setStyleSheet(f"font-size: 18px; font-weight: 600; color: {colour};")
            caption = QLabel(label, holder)
            caption.setObjectName("MetricLabel")
            tiles_grid.addWidget(value, (index // 4) * 2, index % 4)
            tiles_grid.addWidget(caption, (index // 4) * 2 + 1, index % 4)
            self.tiles[key] = value
        tiles_card.body().addLayout(tiles_grid)
        layout.addWidget(tiles_card)

        self.dashboard_hint = Hint("", holder)
        layout.addWidget(self.dashboard_hint)

        charts = QGridLayout()
        charts.setHorizontalSpacing(Metrics.GAP)
        charts.setVerticalSpacing(Metrics.GAP)
        self.chart_days = ChartBox("Расходы по дням (последние 45 дней)", holder)
        self.chart_suppliers = ChartBox("Расходы по поставщикам (топ-10)", holder)
        self.chart_months = ChartBox("Расходы по месяцам", holder)
        self.chart_budget = ChartBox("Распределение бюджета месяца", holder)
        # Месячный график занимает обе колонки: двадцать четыре подписи вида
        # «ноя 24» в половину ширины не помещаются и обрезаются.
        places = (
            (self.chart_days, 0, 0, 1, 1),
            (self.chart_suppliers, 0, 1, 1, 1),
            (self.chart_months, 1, 0, 1, 2),
            (self.chart_budget, 2, 0, 1, 2),
        )
        for box, row, column, rows_span, columns_span in places:
            card = Card(holder)
            card.body().addWidget(box)
            charts.addWidget(card, row, column, rows_span, columns_span)
        # График — не картинка, а способ добраться до строк.
        self.chart_days.activated.connect(self._chart_day)
        self.chart_months.activated.connect(self._chart_month)
        self.chart_suppliers.activated.connect(self._chart_recipient)
        self.chart_budget.activated.connect(self._chart_recipient)
        charts.setColumnStretch(0, 1)
        charts.setColumnStretch(1, 1)
        layout.addLayout(charts)

        plans = Card(holder)
        plans_head = QHBoxLayout()
        plans_head.addWidget(SectionTitle("Подсказки по истории", plans))
        plans_head.addStretch(1)
        self.plan_hint = Hint("", plans)
        plans_head.addWidget(self.plan_hint)
        plans.body().addLayout(plans_head)
        plans.body().addWidget(Hint(
            "Предложения строятся по ритму оплат каждого поставщика. Ничего не "
            "создаётся само — двойной щелчок открывает заполненную карточку.", plans))
        self.plans = QListWidget(plans)
        self.plans.setMinimumHeight(200)
        self.plans.itemDoubleClicked.connect(self._create_from_plan)
        plans.body().addWidget(self.plans)
        layout.addWidget(plans)

        rating = Card(holder)
        rating.body().addWidget(SectionTitle("Рейтинг поставщиков", rating))
        self.rating = DataTable(self._rating_columns(), rating)
        self.rating.setMinimumHeight(240)
        self.rating.item_activated.connect(self._open_supplier_from_rating)
        rating.body().addWidget(self.rating)
        layout.addWidget(rating)

        layout.addStretch(1)
        area.setWidget(holder)
        outer.addWidget(area, 1)
        return page

    def _rating_columns(self) -> list[Column]:
        return [
            Column("Поставщик", lambda s: s.title, width=260, highlight=True),
            Column("Всего, ₽", lambda s: money(s.total), width=140,
                   align=Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                   sort_key=lambda s: s.total),
            Column("Оплат", lambda s: s.count, width=78,
                   align=Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                   sort_key=lambda s: s.count),
            Column("Средняя, ₽", lambda s: money(s.average), width=130,
                   align=Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                   sort_key=lambda s: s.average),
            Column("Максимум, ₽", lambda s: money(s.maximum), width=130,
                   align=Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                   sort_key=lambda s: s.maximum),
            Column("Минимум, ₽", lambda s: money(s.minimum), width=120,
                   align=Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                   sort_key=lambda s: s.minimum),
            Column("Ритм, дн", lambda s: f"{s.median_interval:.0f}" if s.median_interval else "",
                   width=90, align=Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                   sort_key=lambda s: s.median_interval),
            Column("Отсрочка, дн", lambda s: f"{s.median_terms:.0f}" if s.median_terms else "",
                   width=110, align=Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                   sort_key=lambda s: s.median_terms),
            Column("Обычно", lambda s: f"{s.common_day}-го ({s.day_share:.0f} %)"
                   if s.common_day else "", width=120, sort_key=lambda s: s.day_share),
            Column("Последняя", lambda s: f"{s.last_pay:%d.%m.%Y}" if s.last_pay else "",
                   width=110, sort_key=lambda s: s.last_pay or date.min),
            Column("Тишина, дн", lambda s: s.silent_days(), width=100,
                   align=Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                   sort_key=lambda s: s.silent_days()),
        ]

    def refresh_dashboard(self) -> None:
        today = date.today()
        use = self._budget_use(today.year, today.month)
        month_rows = [
            p for p in self.rows
            if p.pay_date and p.pay_date.year == today.year and p.pay_date.month == today.month
        ]
        month_stats = analytics.overview(month_rows)

        self.tiles["budget"].setText(
            f"{money(use.budget.amount)} ₽" if use.budget.amount else "не задан")
        self.tiles["paid"].setText(f"{money(month_stats.paid)} ₽")
        self.tiles["left"].setText(f"{money(month_stats.planned + month_stats.overdue)} ₽")
        self.tiles["overdue"].setText(
            f"{money(self.stats.overdue)} ₽" if self.stats.overdue else "нет")
        self.tiles["count"].setText(str(self.stats.count))
        self.tiles["average"].setText(f"{money(self.stats.average)} ₽")
        self.tiles["biggest"].setText(
            f"{money(self.stats.maximum)} ₽" if self.stats.maximum else "—")
        if self.stats.busiest_day is not None:
            day = self.stats.busiest_day
            self.tiles["busiest"].setText(f"{day.day:%d.%m.%Y}")
            self.tiles["busiest"].setToolTip(
                f"{money(day.total)} ₽ · платежей {day.count}")
        else:
            self.tiles["busiest"].setText("—")

        hints: list[str] = [
            f"Всего в выборке: {money(self.stats.total)} ₽ за {self.stats.count} оплат",
            f"типичный ритм поставщика: {analytics.typical_interval(self.rows):.0f} дн",
            f"медианная отсрочка: {analytics.median_terms(self.rows):.0f} дн",
        ]
        if dateless := [p for p in self.rows if p.pay_date is None and p.status.open]:
            hints.append(
                f"без даты платежа: {len(dateless)} на {money(sum(p.amount for p in dateless))} ₽"
                " — в календарь и бюджет они не попадают")
        self.dashboard_hint.setText(" · ".join(hints))

        self._refresh_charts(month_stats, use)
        self._refresh_plans()
        self.rating.set_items(analytics.by_supplier(self.rows, limit=200))

    def _refresh_charts(self, month_stats: Stats, use: BudgetUse) -> None:
        """Четыре графика по той же выборке. Щелчок по любому ведёт к строкам."""
        today = date.today()

        # Непрерывный ряд вокруг сегодня, а не «последние дни выборки»: данные
        # уходят в будущее на три месяца, и отрезок от конца давал семь
        # разрозненных столбцов при подписи «45 дней».
        window = analytics.daily_window(self.rows, back=30, ahead=14, today=today)
        first, last = window[0][0], window[-1][0]
        self.chart_days.caption.setText(
            f"Расходы по дням · {first:%d.%m} — {last:%d.%m} (сегодня {today:%d.%m})")
        # Подписи оси скрыты: сорок пять дней Qt всё равно обрезает до точек.
        # Отрезок назван в заголовке, точная дата — в подсказке при наведении.
        self.chart_days.show_split_bars(
            [f"{day.day:02d}" for day, _, _, _ in window],
            [paid for _, paid, _, _ in window],
            [planned for _, _, planned, _ in window],
            labels_visible=False,
            payload=[day for day, _, _, _ in window],
            hints=[
                _day_hint(day, paid, planned, count, today)
                for day, paid, planned, count in window
            ])

        top = analytics.by_supplier(self.rows, limit=10)
        self.chart_suppliers.show_horizontal(
            [s.title for s in top], [s.total for s in top], color=Palette.INFO,
            payload=[s.recipient for s in top],
            hints=[
                f"{s.title}\n{money(s.total)} ₽ за {s.count} оплат"
                f"\nсредняя {money(s.average)} ₽"
                + (f"\nобычно каждые {s.median_interval:.0f} дн" if s.median_interval else "")
                + "\n\nщелчок — показать в таблице"
                for s in top
            ])

        # Двенадцать месяцев, а не двадцать четыре: `QBarCategoryAxis` отводит
        # подписи около сорока процентов слота, и на двух годах «ноя 24»
        # обрезается в «но...». История за все годы видна на вкладке «Бюджет».
        months = analytics.by_month(self.rows)[-12:]
        self.chart_months.caption.setText("Расходы по месяцам · последние 12")
        self.chart_months.show_bars(
            [f"{MONTHS[p.start.month - 1][:3].lower()} {p.start.year % 100:02d}" for p in months],
            [p.total for p in months],
            color=Palette.SUCCESS,
            payload=[p.start for p in months],
            hints=[
                f"{p.label}\n{money(p.total)} ₽ за {p.count} оплат"
                + (f"\n{p.change:+.0f} % к предыдущему" if p.previous else "")
                + "\n\nщелчок — открыть месяц в календаре"
                for p in months
            ])

        if use.budget.amount > 0:
            left = max(use.budget.amount - use.total, 0.0)
            self.chart_budget.caption.setText(
                f"Бюджет {MONTHS[today.month - 1].lower()}: {use.percent:.0f} % использовано")
            self.chart_budget.show_pie(
                ["Оплачено", "Предстоит", "Остаток бюджета"],
                [use.spent, use.planned, left])
        else:
            # Бюджета нет — показываем структуру расходов месяца по поставщикам.
            month_top = analytics.by_supplier(
                [p for p in self.rows if p.pay_date
                 and (p.pay_date.year, p.pay_date.month) == (today.year, today.month)],
                limit=12)
            self.chart_budget.caption.setText("Расходы месяца по поставщикам (бюджет не задан)")
            self.chart_budget.show_pie(
                [s.title for s in month_top], [s.total for s in month_top],
                payload=[s.recipient for s in month_top])

    def _chart_day(self, day: object) -> None:
        """Щелчок по столбцу дня — открыть этот день в календаре."""
        if not isinstance(day, date):
            return
        self.tabs.setCurrentIndex(0)
        self.year, self.month = day.year, day.month
        self.refresh_calendar()
        cell = analytics.days_of(self.rows, day.year, day.month).get(day)
        self.show_day(cell if cell is not None else Day(day=day))

    def _chart_month(self, start: object) -> None:
        """Щелчок по столбцу месяца — перевести календарь на него."""
        if not isinstance(start, date):
            return
        self.tabs.setCurrentIndex(0)
        self.year, self.month = start.year, start.month
        self.refresh_calendar()

    def _chart_recipient(self, recipient: object) -> None:
        """Щелчок по поставщику — отобрать его платежи в таблице."""
        if not recipient:
            return
        self.tabs.setCurrentIndex(1)
        self.search.setText(str(recipient))

    def _refresh_plans(self) -> None:
        found = planning.suggestions(self.rows, limit=40)
        self.plans.clear()
        urgent = sum(1 for item in found if item.urgent)
        self.plan_hint.setText(
            f"предложений: {len(found)}"
            + (f" · требуют внимания: {urgent}" if urgent else ""))
        for suggestion in found:
            mark = "⚠ " if suggestion.urgent else ""
            item = QListWidgetItem(
                f"{mark}{suggestion.stats.title}\n"
                f"{suggestion.kind.title} · {suggestion.reason}\n"
                f"предлагается: {suggestion.pay_date:%d.%m.%Y}"
                f" на {money(suggestion.amount)} ₽")
            item.setData(Qt.ItemDataRole.UserRole, suggestion)
            if suggestion.urgent:
                item.setForeground(QColor(Palette.DANGER))
            self.plans.addItem(item)

    def _create_from_plan(self, item: QListWidgetItem) -> None:
        suggestion = item.data(Qt.ItemDataRole.UserRole)
        if suggestion is None:
            return
        self.create_payment(
            recipient=suggestion.stats.recipient,
            amount=suggestion.amount,
            pay_date=suggestion.pay_date,
            supplier_id=suggestion.stats.supplier_id)

    def _open_supplier_from_rating(self, stats) -> None:  # type: ignore[no-untyped-def]
        if stats is None:
            return
        if stats.supplier_id and self._show_supplier is not None:
            self._show_supplier(stats.supplier_id)
            return
        self.tabs.setCurrentIndex(1)
        self.search.setText(stats.recipient)

    # =========================================================================
    # Исполнение плана
    # =========================================================================

    def _plan_fact_tab(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, Metrics.GAP, 0, 0)
        layout.setSpacing(Metrics.GAP)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        previous = QPushButton("‹", page)
        previous.setObjectName("Ghost")
        previous.setFixedWidth(34)
        previous.clicked.connect(lambda: self.shift_month(-1))
        bar.addWidget(previous)

        self.plan_month_label = QLabel("", page)
        self.plan_month_label.setObjectName("SectionTitle")
        self.plan_month_label.setMinimumWidth(170)
        bar.addWidget(self.plan_month_label)

        forward = QPushButton("›", page)
        forward.setObjectName("Ghost")
        forward.setFixedWidth(34)
        forward.clicked.connect(lambda: self.shift_month(1))
        bar.addWidget(forward)

        today_button = QPushButton("Текущий месяц", page)
        today_button.setObjectName("Ghost")
        today_button.clicked.connect(self.show_today)
        bar.addWidget(today_button)
        bar.addStretch(1)

        self.plan_fact_summary = QLabel("", page)
        self.plan_fact_summary.setObjectName("Hint")
        bar.addWidget(self.plan_fact_summary)
        layout.addLayout(bar)

        layout.addWidget(Hint(
            "План — всё намеченное на месяц: присланный Excel, заведённое "
            "вручную, оплаты из заказа и переоценки, заявки из 1С. Факт — "
            "оплаченное из этого же. Красным выделены поставщики, у которых "
            f"недобрали больше {PLAN_DEVIATION_LIMIT:.0f} % намеченного. "
            "Двойной щелчок открывает карточку поставщика.", page))

        self.plan_fact_table = DataTable(self._plan_fact_columns(), page)
        self.plan_fact_table.item_activated.connect(self._open_supplier_from_plan)
        layout.addWidget(self.plan_fact_table, 1)

        self.plan_fact_hint = Hint("", page)
        layout.addWidget(self.plan_fact_hint)
        return page

    def _plan_fact_columns(self) -> list[Column]:
        # Цвет задаётся каждой колонке отдельно: подкрасить строку целиком
        # таблица не умеет, а выбившийся поставщик должен читаться с одного
        # взгляда, а не вылавливаться по одной ячейке.
        def colour(row: PlanFact) -> QColor | None:
            return QColor(Palette.DANGER) if row.off_plan else None

        return [
            Column("Поставщик", lambda r: r.title, width=280, highlight=True, color=colour),
            Column("План, ₽", lambda r: money(r.planned) if r.planned else "—", width=140,
                   align=Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                   sort_key=lambda r: r.planned, color=colour),
            Column("Факт, ₽", lambda r: money(r.actual) if r.actual else "—", width=140,
                   align=Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                   sort_key=lambda r: r.actual, color=colour),
            Column("Осталось, ₽", lambda r: money(r.left) if r.left else "—", width=150,
                   align=Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                   sort_key=lambda r: r.left, color=colour),
            Column("Исполнено, %", _done_text, width=160,
                   align=Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                   sort_key=lambda r: r.done_share if r.done_share is not None
                   else 0.0, color=colour),
            Column("Строк плана", lambda r: r.planned_count, width=145,
                   align=Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                   sort_key=lambda r: r.planned_count, color=colour),
            Column("Оплат", lambda r: r.actual_count, width=100,
                   align=Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                   sort_key=lambda r: r.actual_count, color=colour),
        ]

    def refresh_plan_fact(self) -> None:
        rows = analytics.plan_vs_fact(self.rows, self.year, self.month)
        self.plan_fact_table.set_items(rows)
        self.plan_month_label.setText(f"{MONTHS[self.month - 1]} {self.year}")

        planned, actual, off = analytics.plan_totals(rows)
        if not rows:
            self.plan_fact_summary.setText("за этот месяц оплат нет")
            self.plan_fact_hint.setText(
                "План на месяц загружается кнопкой «План из Excel» → «Загрузить "
                "заполненный план» либо заводится оплатами прямо в программе.")
            return
        self.plan_fact_summary.setText(
            f"поставщиков: {len(rows)} · план {money(planned)} ₽ · "
            f"факт {money(actual)} ₽")

        parts = [f"Осталось оплатить: {money(planned - actual)} ₽"]
        if planned:
            parts.append(f"· исполнено {actual / planned * 100:.1f} %")
        if off:
            parts.append(f"· недобор больше {PLAN_DEVIATION_LIMIT:.0f} % "
                         f"у поставщиков: {off}")
        self.plan_fact_hint.setText(" ".join(parts))

    def _open_supplier_from_plan(self, row: PlanFact) -> None:
        if row is not None and row.supplier_id and self._show_supplier:
            self._show_supplier(row.supplier_id)

    # =========================================================================
    # Бюджет
    # =========================================================================

    def _budget_tab(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, Metrics.GAP, 0, 0)
        layout.setSpacing(Metrics.GAP)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.budget_year = SelectBox(page)
        self.budget_year.currentIndexChanged.connect(self.refresh_budget)
        bar.addWidget(QLabel("Год", page))
        bar.addWidget(self.budget_year)
        set_button = QPushButton("Установить бюджет месяца", page)
        set_button.setObjectName("Primary")
        set_button.clicked.connect(self.edit_budget)
        bar.addWidget(set_button)
        bar.addStretch(1)
        self.budget_summary = Hint("", page)
        bar.addWidget(self.budget_summary)
        layout.addLayout(bar)

        layout.addWidget(Hint(
            "В расчёт входят только оплаты поставщикам. Превышение не запрещает "
            "создавать оплаты — оно предупреждает. Двойной щелчок по месяцу "
            "открывает его бюджет.", page))

        self.budget_table = DataTable(self._budget_columns(), page)
        self.budget_table.item_activated.connect(self._edit_budget_row)
        layout.addWidget(self.budget_table, 1)
        return page

    def _budget_columns(self) -> list[Column]:
        return [
            Column("Месяц", lambda u: MONTHS[u.budget.month - 1], width=120,
                   sort_key=lambda u: u.budget.month),
            Column("Бюджет, ₽", lambda u: money(u.budget.amount) if u.budget.amount else "—",
                   width=150, align=Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                   sort_key=lambda u: u.budget.amount),
            Column("Оплачено, ₽", lambda u: money(u.spent), width=150,
                   align=Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                   sort_key=lambda u: u.spent),
            Column("Предстоит, ₽", lambda u: money(u.planned) if u.planned else "", width=140,
                   align=Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                   sort_key=lambda u: u.planned),
            Column("Использовано, ₽", lambda u: money(u.total), width=150,
                   align=Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                   sort_key=lambda u: u.total),
            Column("Остаток, ₽", lambda u: money(u.left) if u.budget.amount else "",
                   width=140, align=Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                   color=lambda u: QColor(Palette.DANGER) if u.over else None,
                   sort_key=lambda u: u.left),
            Column("Исполнение", lambda u: f"{u.percent:.0f} %" if u.budget.amount else "",
                   width=110, color=lambda u: _budget_color(u, self.settings.payment_budget_warn),
                   sort_key=lambda u: u.percent),
            Column("Оплат", lambda u: u.count, width=80,
                   align=Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                   sort_key=lambda u: u.count),
            Column("Заметка", lambda u: u.budget.note, width=220),
        ]

    def refresh_budget(self) -> None:
        year = int(self.budget_year.currentData() or date.today().year)
        rows = [self._budget_use(year, month) for month in range(1, 13)]
        self.budget_table.set_items(rows)
        planned = sum(u.budget.amount for u in rows)
        used = sum(u.total for u in rows)
        over = [u for u in rows if u.over]
        parts = [f"бюджет года: {money(planned)} ₽", f"использовано: {money(used)} ₽"]
        if over:
            parts.append(f"превышений: {len(over)}")
        self.budget_summary.setText(" · ".join(parts))
        self.budget_summary.setStyleSheet(
            f"color: {Palette.DANGER if over else Palette.TEXT_MUTED}; font-size: 12px;")

    def _budget_use(self, year: int, month: int) -> BudgetUse:
        spent, planned, count = analytics.month_totals(self.rows, year, month)
        budget = self._budgets.get((year, month)) or Budget(year=year, month=month)
        return BudgetUse(budget=budget, spent=spent, planned=planned, count=count)

    def edit_budget(self) -> None:
        year = int(self.budget_year.currentData() or date.today().year)
        month = self.month if year == self.year else date.today().month
        self._open_budget(year, month)

    def _edit_budget_row(self, use: BudgetUse) -> None:
        if use is not None:
            self._open_budget(use.budget.year, use.budget.month)

    def _open_budget(self, year: int, month: int) -> None:
        current = self._budgets.get((year, month))
        dialog = BudgetDialog(
            year, month, current, analytics.month_history(self.rows, month), self)
        if not dialog.exec():
            return
        if dialog.dropped:
            store.delete_budget(year, month)
            self.notify(f"Бюджет {MONTHS[month - 1].lower()} {year} убран", ToastKind.INFO)
        else:
            budget = dialog.result_budget()
            store.save_budget(budget)
            self.notify(
                f"Бюджет {budget.title.lower()}: {money(budget.amount)} ₽", ToastKind.SUCCESS)
        self.reload()

    def _apply_budgets(self, budgets: list[Budget]) -> None:
        self._budgets = {b.period: b for b in budgets}
        years = sorted({b.year for b in self._budgets.values()} | {date.today().year})
        current = self.budget_year.currentData()
        self.budget_year.blockSignals(True)
        self.budget_year.clear()
        for year in years:
            self.budget_year.addItem(str(year), year)
        index = self.budget_year.findData(current or date.today().year)
        self.budget_year.setCurrentIndex(max(index, 0))
        self.budget_year.blockSignals(False)

    # =========================================================================
    # Данные
    # =========================================================================

    def current_filter(self) -> Filter:
        selection = Filter()
        if value := self.status_filter.currentData():
            selection.statuses = (PaymentStatus(value),)
        if value := self.origin_filter.currentData():
            selection.origins = (PaymentOrigin(value),)
        if name := self.supplier_filter.currentData():
            selection.recipient = name
        start, end = self.date_from.value(), self.date_to.value()
        if start and end and start > end:
            # Границы, введённые наоборот, — описка, а не запрос пустой
            # выборки: поменять их местами понятнее, чем показать ноль строк.
            start, end = end, start
            self.date_from.set_value(start)
            self.date_to.set_value(end)
        if start or end:
            selection.start, selection.end = start, end
            return self._with_amounts(selection)
        days = int(self.period_filter.currentData() or 0)
        today = date.today()
        if days == -1:
            last = calendar.monthrange(today.year, today.month)[1]
            selection.start = date(today.year, today.month, 1)
            selection.end = date(today.year, today.month, last)
        elif days == -2:
            selection.start = today
        elif days > 0:
            selection.start = today - timedelta(days=days)
        return self._with_amounts(selection)

    def _with_amounts(self, selection: Filter) -> Filter:
        """Дозаполняет условия, не зависящие от выбранного периода."""
        if value := float(self.amount_from.value()):
            selection.amount_from = value
        if value := float(self.amount_to.value()):
            selection.amount_to = value
        if name := self.responsible_filter.currentData():
            selection.responsible = name
        if name := self.operation_filter.currentData():
            selection.operation = name
        if code := self.direction_filter.currentData():
            selection.direction = code
        if title := self.dds_filter.currentData():
            selection.dds_item = title
        return selection

    def reload(self, *, force: bool = True) -> None:
        """Читает в фоне; смена фильтра может использовать свежие справочники."""
        self._reload_seq += 1
        self._poll_timer.stop()
        self._poll_inflight = False
        if self._move_pending:
            self._reload_pending = bool(self._reload_pending) or force
            return
        seq = self._reload_seq
        source = _source_key()
        if self._metadata_source != source:
            self.import_date_label.hide()
        metadata = self._metadata
        if (force or self._metadata_source != source or metadata is None
                or monotonic() - metadata.loaded_at >= METADATA_TTL
                or metadata.day != date.today()):
            metadata = None
            self._metadata = None
        self._loading = True
        self.progress.setVisible(True)
        self._game.retry.setEnabled(False)
        run_task(
            _load_all, self.current_filter(), metadata, source[0],
            on_result=lambda payload: self._loaded_result(seq, source, payload),
            on_error=lambda message: self._load_failed(seq, source, message))

    def _loaded_result(self, seq: int, source: tuple,
                       payload: PaymentData | PaymentsUnavailable) -> None:
        if seq != self._reload_seq or source != _source_key():
            return
        self._metadata_source = source
        self._loading = False
        if isinstance(payload, PaymentsUnavailable):
            self._show_maintenance(payload)
            return
        if self._in_maintenance():
            self._game.reset()
        self._maintenance_server = None
        self._screen.setCurrentWidget(self._content)
        self._apply_data(payload)
        self._remind_import(payload.metadata.last_import_date)

    def _load_failed(self, seq: int, source: tuple, message: str) -> None:
        if seq != self._reload_seq:
            return
        self._loading = False
        self.progress.setVisible(False)
        self._game.retry.setEnabled(True)
        if self._in_maintenance() and source == _source_key() and store.online():
            self._schedule_poll()
            return
        if _source_error_is_current(source):
            self._failed(message)

    def _in_maintenance(self) -> bool:
        return self._screen.currentWidget() is self._game

    def _show_maintenance(self, reason: PaymentsUnavailable = PaymentsUnavailable.MAINTENANCE) -> None:
        self.invalidate()
        server = transport.session.base_url
        if reason is PaymentsUnavailable.MAINTENANCE:
            self._maintenance_server = server
        self._game.set_unreachable(self._maintenance_server != server)
        if not self._in_maintenance():
            self._screen.setCurrentWidget(self._game)
            for dialog in self.findChildren(QDialog):
                dialog.reject()
        self._game.retry.setEnabled(True)
        self._schedule_poll()

    def _failed(self, message: str) -> None:
        self.progress.setVisible(False)
        self.notify(message, ToastKind.ERROR)

    def _apply_data(self, payload: PaymentData) -> None:
        rows, metadata, overdue = payload.rows, payload.metadata, payload.overdue
        known = metadata.known
        self._metadata = metadata
        self._sync_cursor = payload.cursor
        self.progress.setVisible(False)
        self._game.retry.setEnabled(True)
        self.rows = rows
        self._known = known
        self.stats = analytics.overview(rows)
        self._loaded = True

        self._fill_filter_lists(known)
        self._refresh_filters_summary()
        self._apply_budgets(metadata.budgets)
        self._refresh_views()

        self._total = metadata.total
        self.empty.setVisible(self._total == 0)
        self.tabs.setVisible(self._total > 0)
        self.filters.setVisible(self._total > 0)
        self._update_subtitle()
        last_import_date = metadata.last_import_date
        self.import_date_label.setText(
            f"Последняя загрузка из 1С · {last_import_date:%d.%m.%Y}" if last_import_date
            else "Нет данных о загрузке из 1С")
        self.import_date_label.show()
        unlinked = metadata.unlinked
        self.link_button.setText(
            f"Привязать получателей ({unlinked})" if unlinked else "Привязать получателей")
        self.link_button.setEnabled(unlinked > 0)
        self.duplicates_button.setVisible(self._may_check_duplicates())
        if overdue:
            self.notify(f"Просроченными стали {overdue} оплат", ToastKind.WARNING)
        self._poll_delay = 2000
        self._schedule_poll()

    def _schedule_poll(self, delay: int | None = None) -> None:
        if not store.online() or not self.isVisible():
            return
        if self._in_maintenance():
            self._poll_timer.start(MAINTENANCE_RETRY_MS if delay is None else delay)
        elif self._sync_cursor is not None:
            self._poll_timer.start(
                delay if delay is not None else self._poll_delay + random.randint(0, 250))

    def _poll_changes(self) -> None:
        if self._in_maintenance() and self.isVisible() and not self._loading:
            self.reload()
            return
        if not store.online() or self._sync_cursor is None:
            return
        if not self.isVisible() or self._loading or self._move_pending:
            self._schedule_poll()
            return
        source = _source_key()
        if source != self._metadata_source:
            self.reload()
            return
        if self._poll_inflight:
            return
        self._poll_inflight = True
        seq = self._reload_seq
        run_task(
            _load_changes, self._sync_cursor, self.current_filter(), self._metadata, source[0],
            on_result=lambda delta: self._apply_delta(seq, source, delta),
            on_error=lambda message: self._poll_failed(seq, source, message))

    def _apply_delta(self, seq: int, source: tuple,
                     delta: PaymentDelta | PaymentsUnavailable) -> None:
        if seq != self._reload_seq:
            return
        self._poll_inflight = False
        if source != _source_key():
            self._schedule_poll(0)
            return
        if isinstance(delta, PaymentsUnavailable):
            self._show_maintenance(delta)
            return
        changes = delta.changes
        if changes.reset:
            self._sync_cursor = None
            # Direction/permission changes can move previously unloaded rows
            # into this filter. Refresh its options before taking a new snapshot.
            self._load_directions(after=self.reload)
            return
        self._sync_cursor = changes.cursor
        self._poll_delay = 2000
        if changes.upserted or changes.removed_ids or delta.metadata is not None:
            rows = {row.id: row for row in self.rows}
            for ident in changes.removed_ids:
                rows.pop(ident, None)
            rows.update({row.id: row for row in changes.upserted})
            ordered = sorted(rows.values(), key=lambda row: (row.pay_date or date.min, row.id),
                             reverse=True)
            self._apply_data(PaymentData(ordered, delta.metadata or self._metadata,
                                         cursor=changes.cursor))
        self._schedule_poll(50 if changes.more else None)

    def _poll_failed(self, seq: int, source: tuple, message: str) -> None:
        if seq != self._reload_seq:
            return
        self._poll_inflight = False
        if not transport.session.active:
            self._sync_cursor = None
            if _source_error_is_current(source):
                self.notify(message, ToastKind.WARNING)
            # Authentication expiry switches data.backend() to SQLite. Never
            # leave remote IDs editable against the local database or its dialogs.
            for dialog in self.findChildren(QDialog):
                dialog.reject()
            self.rows = []
            self._refresh_views()
            self.reload()
            return
        # Preserve the cursor and last good rows; reconnect replays missed changes.
        self._poll_delay = min(self._poll_delay * 2, 30000)
        self._schedule_poll()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._schedule_poll(0)

    def hideEvent(self, event) -> None:
        self._poll_timer.stop()
        super().hideEvent(event)

    def _refresh_views(self) -> None:
        """Пересобирает показанное из уже прочитанных строк.

        Ни одного обращения к серверу: календарь, таблица, аналитика, план-факт
        и бюджет — производные от `self.rows`. Отдельно от чтения это нужно
        ради переноса: он меняет дату и статус нескольких известных строк, а
        полное чтение обошлось бы в пять мегабайт ответа на каждое
        перетаскивание.

        Считается только открытая вкладка. Аналитика на семи тысячах строк —
        рейтинг поставщиков и четыре графика — стоит больше сотни миллисекунд,
        и платить их при каждом перетаскивании за экран, на который никто в
        этот момент не смотрит, незачем. Остальные вкладки помечаются
        устаревшими и пересобираются, когда на них перейдут.
        """
        self.stats = analytics.overview(self.rows)
        self._stale = set(range(self.tabs.count()))
        self._refresh_current_tab()

    def _refresh_current_tab(self) -> None:
        """Пересобирает открытую вкладку, если её содержимое устарело."""
        builders = (self.refresh_calendar, self._refresh_table,
                    self.refresh_dashboard, self.refresh_plan_fact,
                    self.refresh_budget)
        index = self.tabs.currentIndex()
        if index in self._stale and 0 <= index < len(builders):
            self._stale.discard(index)
            builders[index]()

    def _refresh_table(self) -> None:
        selected = {row.id for row in self.table.selected_items() if row is not None}
        scroll = self.table.verticalScrollBar().value()
        self.table.set_items(self.rows)
        if selected:
            selection = QItemSelection()
            for row in range(self.table.proxy.rowCount()):
                index = self.table.proxy.index(row, 0)
                payment = index.data(ROLE_PAYLOAD)
                if payment is not None and payment.id in selected:
                    selection.select(index, self.table.proxy.index(
                        row, self.table.proxy.columnCount() - 1))
            self.table.selectionModel().select(selection, QItemSelectionModel.SelectionFlag.Select)
        self.table.verticalScrollBar().setValue(scroll)
        self._update_table_summary()

    def _source_ready(self) -> bool:
        if self._in_maintenance():
            return False
        if self._metadata_source is None or self._metadata_source == _source_key():
            return True
        self.notify("Сеанс или база изменились. Дождитесь обновления оплат.", ToastKind.WARNING)
        self.reload()
        return False

    def _update_subtitle(self) -> None:
        self.subtitle.setText(
            f"Оплат в базе: {self._total} · показано {len(self.rows)} · "
            f"объём выборки {money(self.stats.total)} ₽")

    def _load_directions(self, after: Callable[[], None] | None = None) -> None:
        """Наполняет список направлений с сервера.

        Отдельной задачей: список нужен один раз на вход, а не на каждое
        перечитывание выборки. Без входа направлений нет — список гаснет и
        возвращается к «Все направления»: отбор, который нечем посчитать,
        показывал бы неполный календарь под видом отфильтрованного.
        """
        source = _source_key()

        def fill(items: list) -> None:
            if source != _source_key():
                if after is not None:
                    after()
                return
            current = self.direction_filter.currentData()
            self.direction_filter.blockSignals(True)
            self.direction_filter.clear()
            self.direction_filter.addItem("Все направления", "")
            for item in items:
                self.direction_filter.addItem(item.title, item.code)
            if items:
                self.direction_filter.addItem("Остальные", NO_DIRECTION)
            self.direction_filter.setCurrentIndex(
                max(self.direction_filter.findData(current), 0))
            self.direction_filter.blockSignals(False)
            self.direction_filter.setEnabled(bool(items))
            self.direction_filter.setToolTip(
                _direction_hint(items) if items
                else "Направления доступны после входа в общую базу")
            if after is not None:
                after()

        run_task(directory.directions, on_result=fill, on_error=lambda _: fill([]))

    def _fill_filter_lists(self, known: dict[str, list[str]]) -> None:
        for box, key, label in (
            (self.responsible_filter, "responsible", "Все ответственные"),
            (self.operation_filter, "operations", "Все операции"),
            (self.supplier_filter, "recipients", "Все поставщики"),
        ):
            current = box.currentData()
            box.blockSignals(True)
            box.clear()
            box.addItem(label, "")
            for value in known.get(key, []):
                box.addItem(value, value)
            box.setCurrentIndex(max(box.findData(current), 0))
            box.blockSignals(False)
        self._fill_dds_filter(known.get("dds_items", []))

    def _fill_dds_filter(self, titles: list[str]) -> None:
        """Список статей отбора: все, «без статьи» и сами статьи."""
        box = self.dds_filter
        current = box.currentData()
        box.blockSignals(True)
        box.clear()
        box.addItem("Все статьи ДДС", "")
        box.addItem("Без статьи", dds.NO_ITEM)
        for title in titles:
            box.addItem(title, title)
        box.setCurrentIndex(max(box.findData(current), 0))
        box.blockSignals(False)

    def restore(self) -> None:
        """Первое открытие страницы: читает базу и напоминает про импорт."""
        if self._in_maintenance():
            return
        if self._loaded:
            return
        self._connect()
        self._load_directions()
        self.reload()
        # Не сразу: раздел ещё открывается, и окно поверх него мешало бы показу.
        QTimer.singleShot(400, self._remind_dds_item)

    def invalidate(self) -> None:
        """Забыть загруженное: следующее открытие раздела перечитает базу.

        Нужно, когда оплаты изменились не здесь — например, администратор стёр
        данные общей базы. Перечитывать сразу незачем: раздел в этот момент
        закрыт, а показывать результат некому.
        """
        self._loaded = False
        self._reload_seq += 1
        self._metadata = None
        self.import_date_label.hide()
        self._sync_cursor = None
        self._poll_timer.stop()
        self._poll_inflight = False
        self._loading = False
        if not self._move_pending:
            self.progress.setVisible(False)

    def _connect(self) -> None:
        """Вход в общую базу, если он настроен и ещё не выполнен.

        Отказ от входа не блокирует раздел: приложение возвращается к своей
        локальной базе. Это честнее, чем пустой экран, — человек хотя бы видит
        свои прежние оплаты и может работать, пока сеть не вернётся.
        """
        if transport.session.active or not self.settings.payment_server:
            return
        if ensure_session(self.settings, self):
            self.notify(f"Общая база: {transport.session.full_name}",
                        ToastKind.SUCCESS)
            return
        self.notify("Вход не выполнен — показаны оплаты из локальной базы",
                    ToastKind.WARNING)

    def _remind_dds_item(self) -> None:
        """Напоминание про статью ДДС в заявках на маркетинг.

        Показывается при первом открытии раздела за запуск, пока человек не
        отметил «Больше не показывать». Закрыть окно можно через десять секунд.
        """
        if (self.settings.payment_dds_notice_hidden or not self.isVisible()
                or self._in_maintenance()):
            return
        dialog = NoticeDialog(
            "Статья ДДС в заявках на маркетинг",
            "При создании заявки на <b>маркетинг</b> обязательно выберите "
            "<b>«Статью ДДС»</b>.<br><br>"
            "По умолчанию в новой заявке стоит «Оплата поставщику (бьюти)» или "
            "«(фэшн)» — для маркетинга её нужно заменить на нужную статью, "
            "например «Маркетинг (ГПН)» или «Маркетинг (Адвент)». От статьи "
            "зависят цвет и метка оплаты в календаре и таблице.",
            parent=self)
        dialog.exec()
        if dialog.hide_forever():
            self.settings.payment_dds_notice_hidden = True
            self.settings.save()

    def _remind_import(self, last_import_date: date | None) -> None:
        """Напоминание о свежей выгрузке — раз в неделю, по понедельникам."""
        if not self.settings.payment_import_reminder:
            return
        today = date.today()
        if today.weekday() != 0:
            return
        stamp = today.isoformat()
        if self.settings.payment_import_seen == stamp:
            return
        self.settings.payment_import_seen = stamp
        self.settings.save()
        when = f" Прошлый импорт — {last_import_date:%d.%m.%Y}." if last_import_date else ""
        self.notify(f"Понедельник — время загрузить свежую выгрузку оплат.{when}", ToastKind.INFO)

    # =========================================================================
    # Действия
    # =========================================================================

    def run_import(self) -> None:
        if transport.session.active and not transport.session.is_admin:
            # Отказ здесь, а не после выбора файла: разобрать выгрузку и только
            # потом сообщить, что применить её некуда, — впустую потраченное
            # время пользователя.
            self.notify(
                "Импорт из 1С обновляет оплаты всего отдела и доступен "
                "только администратору", ToastKind.WARNING)
            return
        dialog = ImportDialog(recent=self.settings.recent_payment_import, parent=self)
        dialog.imported.connect(self._after_import)
        dialog.exec()

    def plan_template(self) -> None:
        """Отдаёт менеджеру пустой шаблон плана."""
        dialog = PlanTemplateDialog(
            service.manager_names(self._known.get("responsible", [])),
            manager=self._current_manager(),
            year=self.year,
            month=self.month,
            parent=self)
        dialog.saved.connect(lambda path: self.notify(
            f"Шаблон сохранён: {os.path.basename(path)}", ToastKind.SUCCESS))
        dialog.exec()

    def load_plan(self) -> None:
        """Загружает присланный менеджером план оплат."""
        dialog = PlanImportDialog(
            service.manager_names(self._known.get("responsible", [])), parent=self)
        dialog.loaded.connect(self._after_plan)
        dialog.exec()

    def _after_plan(self, report) -> None:  # type: ignore[no-untyped-def]
        plan = report.plan
        self.notify(
            f"План {plan.manager} за {plan.months_title}: {report.summary}",
            ToastKind.SUCCESS if report.changes else ToastKind.INFO)
        self.reload()

    def _current_manager(self) -> str:
        """Кого подставить в шаблон: вошедшего, если он не администратор.

        Администратор раздаёт шаблоны всему отделу, и его собственное имя в
        шапке было бы не подсказкой, а ошибкой в каждом втором файле.
        """
        if transport.session.active and not transport.session.is_admin:
            return transport.session.full_name
        return ""

    def _after_import(self, report) -> None:  # type: ignore[no-untyped-def]
        self.settings.remember_payment_import(report.path)
        self.settings.save()
        self.notify(
            f"Импорт завершён: {report.summary}",
            ToastKind.SUCCESS if report.changes else ToastKind.INFO)
        self.reload()

    def link_recipients(self) -> None:
        suppliers = service.supplier_names()
        if not suppliers:
            self.notify(
                "Карточек поставщиков пока нет — заведите их на вкладке «Поставщики»",
                ToastKind.WARNING)
            return
        candidates = service.link_candidates(limit=200)
        if not candidates:
            self.notify("Все получатели уже привязаны", ToastKind.SUCCESS)
            return
        dialog = RecipientLinkDialog(candidates, suppliers, parent=self)
        if dialog.exec() and dialog.linked:
            self.notify(f"Привязано получателей: {dialog.linked}", ToastKind.SUCCESS)
            self.reload()

    @staticmethod
    def _may_check_duplicates() -> bool:
        """Проверка дублей отменяет записи отдела: с общей базой — только администратору."""
        return not transport.session.active or transport.session.is_admin

    def check_duplicates(self) -> None:
        if not self._may_check_duplicates():
            self.notify("Проверка дублей доступна только администратору", ToastKind.WARNING)
            return
        dialog = DuplicatesDialog(parent=self)
        dialog.open_requested.connect(self.open_payment)
        dialog.resolved.connect(self._after_duplicates)
        dialog.exec()

    def _after_duplicates(self, done: int, failed: int) -> None:
        text = f"Дубли схлопнуты: отменено записей {done}"
        if failed:
            text += f", не удалось {failed} (подробности в журнале)"
        self.notify(text, ToastKind.WARNING if failed else ToastKind.SUCCESS)
        self.reload()

    def create_payment(
        self,
        *,
        recipient: str = "",
        amount: float = 0.0,
        pay_date: date | None = None,
        supplier_id: int = 0,
        origin: PaymentOrigin = PaymentOrigin.MANUAL,
        origin_ref: str = "",
        comment: str = "",
    ) -> None:
        """Открывает карточку новой оплаты. Ничего не сохраняет до подтверждения."""
        payment = Payment(
            amount=amount,
            pay_date=pay_date,
            recipient=recipient,
            supplier_id=supplier_id,
            responsible=store.current_user(),
            origin=origin,
            origin_ref=origin_ref,
            comment=comment,
        )
        self.open_payment(payment)

    def plan_from_module(
        self,
        *,
        recipient: str = "",
        supplier_id: int = 0,
        amount: float = 0.0,
        terms_days: int = 0,
        comment: str = "",
        origin: str = "manual",
        origin_ref: str = "",
    ) -> None:
        """Заготовка оплаты по итогу заказа или переоценки.

        Дата считается по отсрочке: заданная в карточке поставщика имеет
        приоритет, иначе берётся медиана из истории оплат этому получателю.
        Выходной сдвигается на рабочий день — в истории на субботу и
        воскресенье приходится около трёх процентов оплат.
        """
        if self._in_maintenance():
            return
        try:
            rows = store.list_payments(Filter(recipient=recipient)) if recipient else []
        except transport.PaymentsMaintenance:
            self._show_maintenance()
            return
        days = float(terms_days) or planning.payment_terms(rows)
        stats = analytics.supplier_history(recipient, rows) if rows else None
        moment = planning.suggest_date(
            days,
            common_day=stats.common_day if stats and stats.day_share >= 40 else 0)
        note = comment
        if days:
            source = "профиль поставщика" if terms_days else "история оплат"
            note = f"{note}\nОтсрочка {days:.0f} дн ({source})"

        # Ни заказ, ни переоценка не считают денег: заказ переносит количества,
        # переоценка меняет цены. Сумму берём из истории как отправную точку и
        # прямо об этом пишем — иначе подставленное число выглядит как
        # посчитанный итог и уйдёт в оплату непроверенным.
        total = amount
        if not total and stats is not None and stats.median_amount:
            total = stats.median_amount
            note = (f"{note}\nСумма — медиана прошлых оплат "
                    f"({stats.count} шт), проверьте по счёту")

        try:
            kind = PaymentOrigin(origin)
        except ValueError:
            kind = PaymentOrigin.MANUAL
        self.tabs.setCurrentIndex(0)
        self.year, self.month = moment.year, moment.month
        self.refresh_calendar()
        self.create_payment(
            recipient=recipient,
            amount=total,
            pay_date=moment,
            supplier_id=supplier_id,
            origin=kind,
            origin_ref=origin_ref,
            comment=note.strip())

    def open_payment(self, payment: Payment) -> None:
        if payment is None or not self._source_ready():
            return
        source = _source_key()
        known = self._known
        dialog = PaymentDialog(
            payment,
            recipients=known.get("recipients", []),
            responsible=known.get("responsible", []),
            operations=known.get("operations", []),
            dds_items=known.get("dds_items", []),
            parent=self)
        if not dialog.exec():
            return
        if source != _source_key():
            self.notify("Сеанс изменился. Откройте оплату заново.", ToastKind.WARNING)
            return
        result = dialog.result_payment()
        replaced = dialog.replacement_choice()
        try:
            store.save_payment(result)
        except (ValueError, transport.ServerError) as failure:
            self.notify(str(failure), ToastKind.ERROR)
            if isinstance(failure, transport.ServerError):
                self.reload()
            return
        if replaced is not None and not self._settle_replaced(result, *replaced):
            self.reload()
            return
        self.notify(
            f"{result.title}: {money(result.amount)} ₽ на {result.pay_date:%d.%m.%Y}"
            if result.pay_date else f"{result.title}: сохранено",
            ToastKind.SUCCESS)
        self.reload()

    def _settle_replaced(self, new: Payment, target: Payment, mode: replacement.Mode) -> bool:
        """Отменяет или сокращает оплату поставщика, вместо которого платят.

        Новая оплата к этому моменту уже сохранена, поэтому отказ здесь не
        теряет её: человеку сообщается, что заменяемую оплату нужно поправить
        самому.
        """
        try:
            store.save_payment(replacement.apply(target, new, mode))
        except (ValueError, OSError, transport.ServerError) as failure:
            self.notify(
                f"Оплата сохранена, но «{target.title}» не изменена: {failure}. "
                "Поправьте её вручную.", ToastKind.ERROR)
            return False
        return True

    def focus_search(self) -> None:
        self.tabs.setCurrentIndex(1)
        self.search.setFocus()
        self.search.selectAll()

    def _tab_changed(self, _index: int) -> None:
        if not self._loaded:
            self.reload()
            return
        self._refresh_current_tab()


def _dot(payment: Payment):
    """Кружок цвета статьи ДДС. У неокрашенных — пустое место, если окрашенные
    есть: иначе названия поставщиков в таблице стояли бы не по одной линии."""
    color = marks.color_of(payment.dds_item)
    if color:
        return marks.dot_icon(color)
    return marks.blank_icon() if marks.has_marks() else None


def _tint(payment: Payment):
    color = marks.color_of(payment.dds_item)
    return marks.tint(color) if color else None


def _ink(payment: Payment):
    color = marks.color_of(payment.dds_item)
    return marks.ink(color) if color else None


_P = ParamSpec("_P")
_T = TypeVar("_T")


def _maintenance_result(function: Callable[_P, _T]) -> Callable[_P, _T | PaymentsUnavailable]:
    # Фоновая задача передаёт обычные ошибки строкой. Пауза сервера приходит
    # отдельным результатом, без распознавания текста уведомления.
    @wraps(function)
    def read(*args: _P.args, **kwargs: _P.kwargs) -> _T | PaymentsUnavailable:
        try:
            return function(*args, **kwargs)
        except transport.PaymentsMaintenance:
            return PaymentsUnavailable.MAINTENANCE
        except transport.ServerError as error:
            if isinstance(error, transport.OfflineError) or error.status in (502, 503, 504):
                return PaymentsUnavailable.CONNECTION
            raise
    return read


@_maintenance_result
def _load_all(
    selection: Filter,
    metadata: PaymentMetadata | None = None,
    backend: Any = None,
) -> PaymentData:
    """Весь ввод-вывод выполняется до передачи результата интерфейсу."""
    backend = backend or store.backend()
    get_head = getattr(backend, "changes_head", None)
    cursor = get_head() if get_head is not None else None
    overdue = backend.refresh_overdue() if metadata is None else 0
    rows = backend.list_payments(selection, order="pay_date DESC, id DESC")
    direction_data = metadata.direction_data if metadata is not None else None
    if selection.direction:
        # Направления поставщиков — только на сервере, поэтому отбор идёт по
        # прочитанным строкам и одинаково для общей и для локальной базы.
        if direction_data is None:
            known = directory.directions()
            direction_data = (known, directory.direction_keys(known))
        known, keys = direction_data
        rows = by_direction(
            rows, selection.direction, keys,
            {item.code for item in known if not item.for_people})
    if metadata is not None:
        return PaymentData(rows, replace(metadata, direction_data=direction_data), overdue, cursor)
    return PaymentData(rows, _load_metadata(backend, direction_data), overdue, cursor)


def _load_metadata(backend: Any, direction_data=None) -> PaymentMetadata:
    known = backend.known_values()
    # Справочник статей ДДС едет вместе с остальными списками карточки: сеть
    # здесь уже занята фоновой задачей, и отдельный поход при открытии
    # карточки заставил бы её ждать.
    known["dds_items"] = [item.title for item in dds.catalog()]
    return PaymentMetadata(
        known=known, budgets=backend.budgets(), total=backend.count_payments(),
        unlinked=len(backend.unlinked_recipients()), loaded_at=monotonic(), day=date.today(),
        direction_data=direction_data, last_import_date=_last_import_date(backend))


def _last_import_date(backend: Any) -> date | None:
    try:
        last = backend.last_import()
    except (transport.AuthError, transport.PaymentsMaintenance):
        raise
    except transport.ServerError:
        return None
    if not last or last.get("error"):
        return None
    try:
        finished_at = datetime.fromisoformat(last.get("finished_at", ""))
    except (ValueError, TypeError):
        return None
    if finished_at.tzinfo is not None:
        finished_at = finished_at.astimezone()
    return finished_at.date()


@_maintenance_result
def _load_changes(cursor: Cursor, selection: Filter, metadata: PaymentMetadata,
                  backend: Any) -> PaymentDelta:
    day_changed = metadata.day != date.today()
    if day_changed:
        backend.refresh_overdue()
    changes = backend.changes_since(cursor, selection)
    if changes.reset:
        return PaymentDelta(changes)
    # A large import may span several pages. Refresh shared dictionaries once,
    # after replaying the last page, rather than on every intermediate page.
    need_metadata = changes.metadata or cursor.metadata_dirty or day_changed
    fresh = _load_metadata(backend) if need_metadata and not changes.more else None
    current = fresh or metadata
    if selection.direction:
        direction_data = current.direction_data
        if direction_data is None:
            known = directory.directions()
            direction_data = known, directory.direction_keys(known)
            current = replace(current, direction_data=direction_data)
            fresh = current
        known, keys = direction_data
        picked = by_direction(changes.upserted, selection.direction, keys,
                              {item.code for item in known if not item.for_people})
        excluded = {row.id for row in changes.upserted} - {row.id for row in picked}
        changes = replace(changes, upserted=picked,
                          removed_ids=sorted(set(changes.removed_ids) | excluded))
    return PaymentDelta(changes, fresh)


def _direction_hint(items: list) -> str:
    """Подсказка списка направлений: по какому правилу оплата попадает в отдел."""
    lines: list[str] = []
    for item in items:
        # Написание с потерянной буквой — для сравнения с выгрузкой, а не
        # для показа: второй раз то же имя в подсказке только сбивает.
        people = [name for name, code in RESPONSIBLE_DIRECTIONS.items()
                  if code == item.code and "?" not in name]
        operations = [f"«{name}»" for name, code in OPERATION_DIRECTIONS.items()
                      if code == item.code]
        text = f"{item.title} — оплаты поставщикам этого направления"
        if operations:
            text += f" и операции 1С {', '.join(operations)}"
        if people:
            text += f", а также всё, что оформили: {', '.join(people)}"
        lines.append(text)
    if any(not item.for_people for item in items):
        lines.append("Статья расхода важнее отдела: аренда магазина Fashion — "
                     "в «Аренде», а не в Fashion")
    lines.append("Остальные — всё, что не попало ни в одно направление")
    return "\n".join(lines)


def _done_text(row: PlanFact) -> str:
    share = row.done_share
    return "—" if share is None else f"{share:.1f} %"


def _weekday(moment: date) -> str:
    names = ("понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье")
    return names[moment.weekday()]


def _terms_days(payment: Payment) -> int:
    if payment.pay_date is None or payment.request_date is None:
        return -1
    return (payment.pay_date - payment.request_date).days


def _terms_text(payment: Payment) -> str:
    days = _terms_days(payment)
    return f"{days} дн" if days >= 0 else ""


def _before_text(payment: Payment) -> str:
    """Прежняя сумма и кто её поменял — пусто, если сумму не трогали."""
    if not payment.amount_changed:
        return ""
    who = ", ".join(part for part in (
        payment.amount_changed_by,
        f"{payment.amount_changed_at:%d.%m}" if payment.amount_changed_at else "")
        if part)
    return money(payment.amount_before or 0.0) + (f" · {who}" if who else "")


def _files_text(payment: Payment) -> str:
    if payment.files:
        return f"{payment.files} шт"
    return "есть в 1С" if payment.had_files else ""


def _budget_color(use: BudgetUse, threshold: float) -> QColor | None:
    if use.budget.amount <= 0:
        return None
    if use.over:
        return QColor(Palette.DANGER)
    if use.near(threshold):
        return QColor(Palette.WARNING)
    return QColor(Palette.SUCCESS)


def _day_hint(day: date, paid: float, planned: float, count: int, today: date) -> str:
    """Подсказка столбца дня: факт, план и приглашение открыть день."""
    lines = [f"{day:%d.%m.%Y}, {_weekday(day)}"]
    if not count:
        lines.append("оплат нет")
        return "\n".join(lines)
    if paid:
        lines.append(f"оплачено: {money(paid)} ₽")
    if planned:
        lines.append(f"предстоит: {money(planned)} ₽" + (" (план)" if day > today else ""))
    lines.append(f"платежей: {count}")
    lines.append("")
    lines.append("щелчок — открыть день в календаре")
    return "\n".join(lines)
