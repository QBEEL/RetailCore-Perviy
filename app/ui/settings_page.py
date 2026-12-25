"""Настройки поиска, сопоставления и сохранения. Изменения применяются сразу."""
from __future__ import annotations

from html import escape
from typing import Callable

from PySide6.QtCore import QSignalBlocker, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from .. import __version__
from ..core import appdata, autostart, changelog, mail, snapshots
from ..core.models import DEFAULT_SEARCH_ROLES, DEFAULT_WEIGHTS, FieldRole, Sheet
from ..core.payments import LEVEL_PRESETS
from ..core.settings import DEFAULT_FILL_ROLES, AppSettings, PaymentHeatmapStyle
from ..core.vpn import (
    VlessError, VpnManager, load_link, load_subscription, save_link, save_subscription,
    subscription,
)
from ..core.vpn import parse as parse_vless
from . import icons
from .tasks import run_task
from .theme import Metrics, Palette, apply_theme
from .tray import AppTray
from .widgets.calendar_grid import LevelLegend
from .widgets.common import Card, Divider, Hint, SectionTitle, Subtitle, Title
from .widgets.inputs import DecimalInput, NumberInput, SelectBox
from .widgets.toast import ToastKind

# Поля, доступные для поиска. Порядок — по убыванию значимости.
_SEARCH_FIELDS: tuple[FieldRole, ...] = (
    FieldRole.ARTICLE, FieldRole.SKU, FieldRole.EAN, FieldRole.NAME, FieldRole.NAME_ALT,
    FieldRole.BRAND, FieldRole.CATEGORY, FieldRole.VOLUME, FieldRole.COLOR, FieldRole.SIZE,
    FieldRole.MANUFACTURER, FieldRole.DESCRIPTION, FieldRole.NOTE,
)
_FILL_FIELDS: tuple[FieldRole, ...] = (
    FieldRole.EAN, FieldRole.ARTICLE, FieldRole.SKU, FieldRole.PRICE,
    FieldRole.BRAND, FieldRole.CATEGORY, FieldRole.MANUFACTURER,
)


class SettingsPage(QWidget):
    """Все настройки в одном месте; сохраняются автоматически."""

    theme_changed = Signal()

    def __init__(
        self,
        settings: AppSettings,
        notify: Callable[[str, ToastKind], None],
        parent: QWidget | None = None,
        check_updates: Callable[[], None] | None = None,
        vpn: VpnManager | None = None,
        on_window_changed: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self.settings = settings
        self._on_window_changed = on_window_changed
        self.notify = notify
        self._check_updates = check_updates
        self._vpn = vpn
        self._vpn_servers: list = []
        self._vpn_servers_for = ""
        self._role_boxes: dict[FieldRole, QCheckBox] = {}
        self._weight_boxes: dict[FieldRole, DecimalInput] = {}
        self._fill_boxes: dict[FieldRole, QCheckBox] = {}
        self._mapping_boxes: list[tuple[int, SelectBox]] = []
        self._mapping_sheet: Sheet | None = None
        self._build()

    def _build(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(Metrics.PAD + 6, Metrics.PAD + 2, Metrics.PAD + 6, Metrics.PAD)
        outer.setSpacing(Metrics.GAP)
        outer.addWidget(Title("Настройки", self))
        outer.addWidget(Subtitle("Изменения сохраняются автоматически и применяются к следующему поиску.", self))

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        content = QWidget(scroll)
        self._body = QVBoxLayout(content)
        self._body.setContentsMargins(0, 0, 8, 0)
        self._body.setSpacing(Metrics.GAP)

        self._body.addWidget(self._appearance_card())
        self._body.addWidget(self._search_fields_card())
        self._body.addWidget(self._search_behaviour_card())
        self._body.addWidget(self._matching_card())
        self._body.addWidget(self._fill_card())
        self._body.addWidget(self._mapping_card())
        self._body.addWidget(self._payments_card())
        self._body.addWidget(self._history_card())
        if vpn_card := self._vpn_card():
            self._body.addWidget(vpn_card)
        self._body.addWidget(self._mail_card())
        if AppTray.supported():
            self._body.addWidget(self._window_card())
        self._body.addWidget(self._updates_card())
        self._body.addWidget(self._changelog_card())
        self._body.addStretch(1)

        scroll.setWidget(content)
        outer.addWidget(scroll, 1)

    # --- разделы --------------------------------------------------------------

    def _appearance_card(self) -> Card:
        card = Card(self)
        body = card.body()
        body.addWidget(SectionTitle("Оформление", card))
        self.dark_mode_switch = QCheckBox("Тёмная тема", card)
        self.dark_mode_switch.setChecked(self.settings.dark_mode)
        self.dark_mode_switch.toggled.connect(self._set_dark_mode)
        body.addWidget(self.dark_mode_switch)
        return card

    def _set_dark_mode(self, checked: bool) -> None:
        self.settings.dark_mode = checked
        self.settings.save()
        apply_theme(QApplication.instance(), checked)
        self._refresh_heatmap_preview()
        self.theme_changed.emit()

    def _search_fields_card(self) -> Card:
        card = Card(self)
        body = card.body()
        body.addWidget(SectionTitle("Где искать", card))
        body.addWidget(Hint(
            "Отметьте поля, по которым выполняется поиск. Вес задаёт важность поля: "
            "совпадение в поле с большим весом даёт более высокую оценку.", card))

        grid = QGridLayout()
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(6)
        grid.addWidget(_column_label("Поле", card), 0, 0)
        grid.addWidget(_column_label("Вес", card), 0, 1)
        grid.addWidget(_column_label("Поле", card), 0, 3)
        grid.addWidget(_column_label("Вес", card), 0, 4)
        grid.setColumnStretch(2, 1)
        grid.setColumnMinimumWidth(2, 24)

        half = (len(_SEARCH_FIELDS) + 1) // 2
        for index, role in enumerate(_SEARCH_FIELDS):
            row = index % half + 1
            column = 0 if index < half else 3

            box = QCheckBox(role.title, card)
            box.setChecked(role in self.settings.search.roles)
            box.toggled.connect(lambda checked, r=role: self._toggle_role(r, checked))
            self._role_boxes[role] = box
            grid.addWidget(box, row, column)

            weight = DecimalInput(card)
            weight.setRange(0.1, 2.0)
            weight.setSingleStep(0.05)
            weight.setDecimals(2)
            weight.setFixedWidth(78)
            weight.setValue(self.settings.search.weight(role))
            weight.valueChanged.connect(lambda value, r=role: self._set_weight(r, value))
            self._weight_boxes[role] = weight
            grid.addWidget(weight, row, column + 1)

        body.addLayout(grid)
        body.addWidget(Divider(card))

        buttons = QHBoxLayout()
        select_all = QPushButton("Отметить все", card)
        select_all.clicked.connect(lambda: self._set_all_roles(True))
        clear_all = QPushButton("Снять все", card)
        clear_all.clicked.connect(lambda: self._set_all_roles(False))
        restore = QPushButton("По умолчанию", card)
        restore.clicked.connect(self._restore_defaults)
        buttons.addWidget(select_all)
        buttons.addWidget(clear_all)
        buttons.addWidget(restore)
        buttons.addStretch(1)
        body.addLayout(buttons)
        return card

    def _search_behaviour_card(self) -> Card:
        card = Card(self)
        body = card.body()
        body.addWidget(SectionTitle("Нечёткий поиск", card))
        body.addWidget(Hint("Позволяет находить записи при опечатках и различиях в написании.", card))

        self.fuzzy_box = QCheckBox("Учитывать опечатки", card)
        self.fuzzy_box.setChecked(self.settings.search.fuzzy_enabled)
        self.fuzzy_box.toggled.connect(self._set_fuzzy)
        body.addWidget(self.fuzzy_box)

        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(8)
        self.fuzzy_threshold = _spin(card, 40, 100, self.settings.search.fuzzy_threshold, 1.0, 0)
        self.fuzzy_threshold.valueChanged.connect(self._set_fuzzy_threshold)
        grid.addWidget(QLabel("Порог схожести, %", card), 0, 0)
        grid.addWidget(self.fuzzy_threshold, 0, 1)
        grid.addWidget(Hint("Ниже порога записи не попадают в выдачу", card), 0, 2)

        self.min_score = _spin(card, 0, 100, self.settings.search.min_score, 1.0, 0)
        self.min_score.valueChanged.connect(self._set_min_score)
        grid.addWidget(QLabel("Минимальная оценка, %", card), 1, 0)
        grid.addWidget(self.min_score, 1, 1)
        grid.addWidget(Hint("Отсекает слабые совпадения в результатах", card), 1, 2)
        grid.setColumnStretch(2, 1)
        body.addLayout(grid)
        return card

    def _matching_card(self) -> Card:
        card = Card(self)
        body = card.body()
        body.addWidget(SectionTitle("Сопоставление", card))

        self.volume_box = QCheckBox("Требовать совпадения объёма", card)
        self.volume_box.setChecked(self.settings.match.enforce_volume)
        self.volume_box.setToolTip(
            "Не позволяет привязать строку на 50 мл к записи на 10 мл: такие варианты "
            "уходят в «Требует проверки» вместо автоматической подстановки.")
        self.volume_box.toggled.connect(self._set_enforce_volume)
        body.addWidget(self.volume_box)
        body.addWidget(Hint(
            "Рекомендуется оставить включённым: без этой проверки в файл могут попасть "
            "цена и артикул от другого объёма того же товара.", card))

        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(8)

        self.tolerance = _spin(card, 0, 50, self.settings.match.volume_tolerance * 100, 1.0, 0)
        self.tolerance.valueChanged.connect(self._set_tolerance)
        grid.addWidget(QLabel("Допуск по объёму, %", card), 0, 0)
        grid.addWidget(self.tolerance, 0, 1)
        grid.addWidget(Hint("195 мл и 200 мл считаются одним товаром", card), 0, 2)

        self.match_threshold = _spin(card, 40, 100, self.settings.match.fuzzy_threshold, 1.0, 0)
        self.match_threshold.valueChanged.connect(self._set_match_threshold)
        grid.addWidget(QLabel("Порог по названию, %", card), 1, 0)
        grid.addWidget(self.match_threshold, 1, 1)
        grid.addWidget(Hint("Насколько названия должны быть похожи", card), 1, 2)

        self.auto_accept = _spin(card, 50, 100, self.settings.match.auto_accept, 1.0, 0)
        self.auto_accept.valueChanged.connect(self._set_auto_accept)
        grid.addWidget(QLabel("Принимать без проверки, %", card), 2, 0)
        grid.addWidget(self.auto_accept, 2, 1)
        grid.addWidget(Hint("Ниже этой оценки строка помечается «Требует проверки»", card), 2, 2)
        grid.setColumnStretch(2, 1)
        body.addLayout(grid)
        return card

    def _fill_card(self) -> Card:
        card = Card(self)
        body = card.body()
        body.addWidget(SectionTitle("Что записывать в целевой файл", card))
        body.addWidget(Hint("Значения берутся из каталога и записываются в одноимённые колонки цели.", card))

        row = QHBoxLayout()
        row.setSpacing(16)
        for role in _FILL_FIELDS:
            box = QCheckBox(role.title, card)
            box.setChecked(role in self.settings.fill_roles)
            box.toggled.connect(lambda checked, r=role: self._toggle_fill(r, checked))
            self._fill_boxes[role] = box
            row.addWidget(box)
        row.addStretch(1)
        body.addLayout(row)

        self.overwrite_box = QCheckBox("Перезаписывать уже заполненные ячейки", card)
        self.overwrite_box.setChecked(self.settings.overwrite_filled)
        self.overwrite_box.setToolTip("По умолчанию заполняются только пустые ячейки")
        self.overwrite_box.toggled.connect(self._set_overwrite)
        body.addWidget(self.overwrite_box)
        return card

    def _mapping_card(self) -> Card:
        card = Card(self)
        self._mapping_body = card.body()
        self._mapping_body.addWidget(SectionTitle("Колонки файла", card))
        self._mapping_hint = Hint(
            "Роли колонок определяются автоматически. Загрузите файл, чтобы изменить их вручную.", card)
        self._mapping_body.addWidget(self._mapping_hint)
        self._mapping_grid = QGridLayout()
        self._mapping_grid.setHorizontalSpacing(14)
        self._mapping_grid.setVerticalSpacing(6)
        self._mapping_body.addLayout(self._mapping_grid)
        return card

    def _payments_card(self) -> Card:
        card = Card(self)
        body = card.body()
        body.addWidget(SectionTitle("Оплаты", card))
        body.addWidget(Hint(
            "Цвет клетки в календаре показывает сумму оплат за день. "
            "Значения по умолчанию учитывают историю оплат с медианой около "
            "1,4 млн ₽ за день.", card))

        style_row = QHBoxLayout()
        style_label = QLabel("Стиль тепловой карты", card)
        style_row.addWidget(style_label)
        self.heatmap_style = SelectBox(card)
        style_label.setBuddy(self.heatmap_style)
        for style, name in (
            (PaymentHeatmapStyle.BLUE, "Синий"),
            (PaymentHeatmapStyle.GREEN, "Зелёный"),
            (PaymentHeatmapStyle.WARM, "Тёплый"),
            (PaymentHeatmapStyle.GRAY, "Монохромный"),
        ):
            self.heatmap_style.addItem(name, style.value)
        self.heatmap_style.setCurrentIndex(
            self.heatmap_style.findData(self.settings.payment_heatmap_style.value))
        self.heatmap_style.currentIndexChanged.connect(self._set_heatmap_style)
        style_row.addWidget(self.heatmap_style)
        style_row.addStretch(1)
        body.addLayout(style_row)

        self.heatmap_preview = LevelLegend(card, show_marks=False)
        body.addWidget(self.heatmap_preview)

        preset_row = QHBoxLayout()
        preset_row.addWidget(QLabel("Готовые шкалы", card))
        self.levels_preset = SelectBox(card)
        self.levels_preset.setMinimumWidth(300)
        for name, values in LEVEL_PRESETS.items():
            self.levels_preset.addItem(name, list(values))
        self.levels_preset.activated.connect(self._apply_level_preset)
        preset_row.addWidget(self.levels_preset)
        preset_row.addStretch(1)
        body.addLayout(preset_row)

        levels_row = QHBoxLayout()
        levels_row.setSpacing(8)
        self.level_inputs: list[NumberInput] = []
        captions = ("Уровень 1 до", "Уровень 2 до", "Уровень 3 до")
        for index, caption in enumerate(captions):
            levels_row.addWidget(QLabel(caption, card))
            field = NumberInput(card)
            field.setRange(1_000, 1_000_000_000)
            field.setSingleStep(50_000)
            field.setGroupSeparatorShown(True)
            field.setSuffix(" ₽")
            field.setValue(int(self.settings.day_levels[index]))
            field.valueChanged.connect(self._set_levels)
            levels_row.addWidget(field)
            self.level_inputs.append(field)
        levels_row.addStretch(1)
        body.addLayout(levels_row)

        body.addWidget(Divider(card))
        warn_row = QHBoxLayout()
        warn_row.addWidget(QLabel("Предупреждать о бюджете при", card))
        self.budget_warn = NumberInput(card)
        self.budget_warn.setRange(50, 100)
        self.budget_warn.setSuffix(" %")
        self.budget_warn.setValue(int(self.settings.payment_budget_warn))
        self.budget_warn.valueChanged.connect(self._set_budget_warn)
        warn_row.addWidget(self.budget_warn)
        warn_row.addStretch(1)
        body.addLayout(warn_row)

        self.import_reminder = QCheckBox(
            "Напоминать по понедельникам о свежей выгрузке оплат", card)
        self.import_reminder.setChecked(self.settings.payment_import_reminder)
        self.import_reminder.toggled.connect(self._set_import_reminder)
        body.addWidget(self.import_reminder)
        self._refresh_heatmap_preview()
        return card

    def _apply_level_preset(self, index: int) -> None:
        values = self.levels_preset.itemData(index)
        if not values:
            return
        for field, value in zip(self.level_inputs, values):
            field.blockSignals(True)
            field.setValue(int(value))
            field.blockSignals(False)
        self._set_levels()

    def _set_levels(self) -> None:
        """Пороги должны идти по возрастанию, иначе уровень дня не определить."""
        values = sorted(field.value() for field in self.level_inputs)
        for field, value in zip(self.level_inputs, values):
            if field.value() != value:
                field.blockSignals(True)
                field.setValue(value)
                field.blockSignals(False)
        self.settings.payment_levels = [float(v) for v in values]
        self.settings.save()
        self._refresh_heatmap_preview()

    def _set_heatmap_style(self, index: int) -> None:
        self.settings.payment_heatmap_style = PaymentHeatmapStyle(self.heatmap_style.itemData(index))
        self.settings.save()
        self._refresh_heatmap_preview()

    def _refresh_heatmap_preview(self) -> None:
        self.heatmap_preview.show_levels(self.settings.day_levels, self.settings.payment_heatmap_style)

    def _set_budget_warn(self, value: int) -> None:
        self.settings.payment_budget_warn = float(value)
        self.settings.save()

    def _set_import_reminder(self, checked: bool) -> None:
        self.settings.payment_import_reminder = bool(checked)
        self.settings.save()

    def _history_card(self) -> Card:
        card = Card(self)
        body = card.body()
        body.addWidget(SectionTitle("История данных", card))
        body.addWidget(Hint(
            "Каждая загрузка каталога сохраняется целиком, чтобы можно было сравнить "
            "ассортимент и цены между периодами. Повторная загрузка того же файла "
            "новую версию не создаёт.", card))

        self.snapshots_box = QCheckBox("Сохранять снимки загрузок", card)
        self.snapshots_box.setChecked(self.settings.snapshots_enabled)
        self.snapshots_box.toggled.connect(self._set_snapshots)
        body.addWidget(self.snapshots_box)

        self.snapshots_info = Hint("", card)
        body.addWidget(self.snapshots_info)

        row = QHBoxLayout()
        open_folder = QPushButton("Открыть папку с данными", card)
        open_folder.setIcon(icons.icon("folder"))
        open_folder.clicked.connect(self._open_data_dir)
        row.addWidget(open_folder)
        row.addStretch(1)
        body.addLayout(row)
        self._refresh_snapshots_info()
        return card

    def _refresh_snapshots_info(self) -> None:
        try:
            count = len(snapshots.list_snapshots())
            size = snapshots.database_size() / 1024 / 1024
        except Exception as error:  # noqa: BLE001 — сводка не должна ломать настройки
            self.snapshots_info.setText(f"База истории недоступна: {error}")
            return
        self.snapshots_info.setText(
            f"Сохранено снимков: {count} · размер базы: {size:.1f} МБ"
            if count else "Снимков пока нет.")

    def _open_data_dir(self) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(appdata.data_dir()))

    def _vpn_card(self) -> Card | None:
        """Туннель через свой сервер: сайты в браузере открываются с его адреса.

        Карточки нет там, где туннель невозможен (не Windows), и когда
        менеджера не передали, — как в проверках, которым он не нужен.
        """
        vpn = self._vpn
        if vpn is None or not vpn.supported:
            return None
        card = Card(self)
        body = card.body()
        body.addWidget(SectionTitle("Доступ через Финляндию", card))
        body.addWidget(Hint(
            "Сайты в браузере открываются через ваш сервер. Права администратора не "
            "нужны: программа пропишет системный прокси только для вашей учётной записи "
            "и вернёт прежний при выключении. Российские сайты, сервер оплат и «Честный "
            "ЗНАК» идут напрямую. Программы, которые не читают системный прокси, "
            "туннелем не пользуются.", card))

        row = QHBoxLayout()
        row.setSpacing(9)
        self.vpn_link = QLineEdit(card)
        # Ссылка равносильна ключу к серверу: по умолчанию она скрыта, как токен
        # в разделе маркировки.
        self.vpn_link.setEchoMode(QLineEdit.EchoMode.Password)
        self.vpn_link.setPlaceholderText("Ссылка подписки https://… или ссылка сервера vless://…")
        self.vpn_link.setText(load_subscription() or load_link())
        row.addWidget(self.vpn_link, 1)
        shown = QCheckBox("Показать", card)
        shown.toggled.connect(lambda on: self.vpn_link.setEchoMode(
            QLineEdit.EchoMode.Normal if on else QLineEdit.EchoMode.Password))
        row.addWidget(shown)
        body.addLayout(row)

        # Список серверов подписки. Пуст, пока подписку не загрузили.
        self.vpn_server = SelectBox(card)
        self.vpn_server.currentIndexChanged.connect(self._vpn_server_chosen)
        self.vpn_server.hide()
        body.addWidget(self.vpn_server)

        buttons = QHBoxLayout()
        self.vpn_toggle = QPushButton("Включить", card)
        self.vpn_toggle.clicked.connect(self._toggle_vpn)
        buttons.addWidget(self.vpn_toggle)
        self.vpn_reload = QPushButton("Обновить список", card)
        self.vpn_reload.clicked.connect(self._reload_vpn_servers)
        buttons.addWidget(self.vpn_reload)
        self.vpn_check = QPushButton("Проверить адрес", card)
        self.vpn_check.clicked.connect(self._check_vpn_address)
        buttons.addWidget(self.vpn_check)
        buttons.addStretch(1)
        body.addLayout(buttons)

        self.vpn_status = Hint("", card)
        body.addWidget(self.vpn_status)
        self.refresh_vpn()
        return card

    def refresh_vpn(self) -> None:
        """Приводит кнопки и строку состояния в соответствие с туннелем."""
        vpn = self._vpn
        if vpn is None or not hasattr(self, "vpn_toggle"):
            return
        active = vpn.active
        self.vpn_toggle.setEnabled(True)
        self.vpn_toggle.setText("Выключить" if active else "Включить")
        self.vpn_check.setEnabled(active)
        self.vpn_reload.setEnabled(not active)
        self.vpn_link.setEnabled(not active)
        self.vpn_server.setEnabled(not active)
        self.vpn_server.setVisible(bool(self._vpn_servers))
        if active:
            name = self._vpn_active_name()
            self.vpn_status.setText(
                f"Работает{f' через «{name}»' if name else ''}, локальный прокси {vpn.proxy_address}.")
        elif vpn.last_error:
            self.vpn_status.setText(f"Выключен. {vpn.last_error}")
        else:
            self.vpn_status.setText("Выключен.")

    def _vpn_active_name(self) -> str:
        """Название сервера, с которым работает туннель.

        Туннель мог подняться при запуске приложения, до открытия этой
        страницы, поэтому имя берётся из сохранённой ссылки, а не из памяти.
        """
        try:
            return parse_vless(load_link()).name
        except VlessError:
            return ""

    def _toggle_vpn(self) -> None:
        vpn = self._vpn
        if vpn is None:
            return
        if vpn.active:
            self.settings.vpn_enabled = False
            self._save()
            self._vpn_busy("Выключение…")
            run_task(vpn.stop, on_result=lambda _: self.refresh_vpn(),
                     on_error=self._vpn_failed)
            return
        text = self.vpn_link.text().strip()
        if subscription.is_subscription(text):
            if self._vpn_servers and self._vpn_servers_for == text:
                self._vpn_begin(self._vpn_servers[self.vpn_server.currentIndex()], text)
                return
            self._vpn_busy("Загрузка подписки…")
            run_task(subscription.fetch, text,
                     on_result=lambda links: self._vpn_subscription_loaded(text, links, connect=True),
                     on_error=self._vpn_failed)
            return
        try:
            link = parse_vless(text)
        except VlessError as error:
            vpn.last_error = str(error)
            self.refresh_vpn()
            self.notify(str(error), ToastKind.ERROR)
            return
        self._vpn_begin(link, "")

    def _reload_vpn_servers(self) -> None:
        text = self.vpn_link.text().strip()
        if not subscription.is_subscription(text):
            self.notify("Вставьте ссылку подписки — она начинается с https://", ToastKind.WARNING)
            return
        self._vpn_busy("Загрузка подписки…")
        run_task(subscription.fetch, text,
                 on_result=lambda links: self._vpn_subscription_loaded(text, links, connect=False),
                 on_error=self._vpn_failed)

    def _vpn_subscription_loaded(self, url: str, links: list, connect: bool) -> None:
        """Заполняет список серверов; при включении сразу поднимает выбранный."""
        self._vpn_servers, self._vpn_servers_for = links, url
        chosen = subscription.preferred(links, self.settings.vpn_server)
        self.vpn_server.blockSignals(True)
        self.vpn_server.clear()
        for link in links:
            self.vpn_server.addItem(link.name or f"{link.host}:{link.port}")
        self.vpn_server.setCurrentIndex(links.index(chosen))
        self.vpn_server.blockSignals(False)
        if connect:
            self._vpn_begin(chosen, url)
            return
        self.refresh_vpn()
        self.vpn_status.setText(f"Серверов в подписке: {len(links)}. Выберите нужный и нажмите «Включить».")

    def _vpn_server_chosen(self, index: int) -> None:
        if 0 <= index < len(self._vpn_servers):
            self.settings.vpn_server = self._vpn_servers[index].name
            self._save()

    def _vpn_begin(self, link, subscription_url: str) -> None:
        """Запоминает выбранный сервер и поднимает туннель в фоне.

        В `link.txt` ложится ссылка именно этого сервера, а не подписки: при
        запуске приложения туннель поднимается без обращения к сети.
        """
        save_link(link.raw)
        save_subscription(subscription_url)
        self.settings.vpn_server = link.name
        self._vpn_busy("Подключение…")
        run_task(self._vpn.start, link, on_result=self._vpn_started, on_error=self._vpn_failed)

    def _vpn_started(self, _: object) -> None:
        self.settings.vpn_enabled = True
        self._save()
        self.refresh_vpn()
        self.notify("Туннель включён. Проверьте адрес кнопкой рядом.", ToastKind.SUCCESS)

    def _vpn_failed(self, message: str) -> None:
        if self._vpn is not None:
            self._vpn.last_error = message
        self.refresh_vpn()
        self.notify(message, ToastKind.ERROR)

    def _vpn_busy(self, text: str) -> None:
        self.vpn_toggle.setEnabled(False)
        self.vpn_reload.setEnabled(False)
        self.vpn_check.setEnabled(False)
        self.vpn_status.setText(text)

    def _check_vpn_address(self) -> None:
        vpn = self._vpn
        if vpn is None or not vpn.active:
            return
        self.vpn_check.setEnabled(False)
        self.vpn_status.setText("Проверка адреса…")
        run_task(vpn.exit_ip, on_result=self._vpn_address_found, on_error=self._vpn_address_failed)

    def _vpn_address_found(self, address: str) -> None:
        self.refresh_vpn()
        self.vpn_status.setText(f"Работает. Ваш внешний адрес через туннель: {address}.")

    def _vpn_address_failed(self, message: str) -> None:
        self.refresh_vpn()
        self.vpn_status.setText(f"Работает, но адрес узнать не удалось. {message}")

    def _window_card(self) -> Card:
        card = Card(self)
        body = card.body()
        body.addWidget(SectionTitle("Окно программы", card))
        self.autostart_checkbox = QCheckBox("Запускать RetailCore при входе в Windows", card)
        try:
            self.autostart_checkbox.setChecked(autostart.enabled())
        except OSError:
            self.autostart_checkbox.setEnabled(False)
            self.autostart_checkbox.setToolTip("Не удалось прочитать настройки автозапуска Windows.")
        self.autostart_checkbox.toggled.connect(self._set_autostart)
        body.addWidget(self.autostart_checkbox)

        self.start_in_tray_checkbox = QCheckBox("При автозапуске сразу сворачивать в трей", card)
        self.start_in_tray_checkbox.setChecked(self.settings.start_in_tray)
        self.start_in_tray_checkbox.setEnabled(self.autostart_checkbox.isChecked())
        self.start_in_tray_checkbox.toggled.connect(self._set_start_in_tray)
        body.addWidget(self.start_in_tray_checkbox)

        self.keep_tray_icon_checkbox = QCheckBox("Всегда показывать значок в трее", card)
        self.keep_tray_icon_checkbox.setChecked(self.settings.keep_tray_icon)
        self.keep_tray_icon_checkbox.setToolTip(
            "Значок работает, даже если отключено сворачивание в трей при закрытии окна.")
        self.keep_tray_icon_checkbox.toggled.connect(self._set_keep_tray_icon)
        body.addWidget(self.keep_tray_icon_checkbox)

        self.tray_checkbox = QCheckBox("Сворачивать в трей при закрытии окна", card)
        self.tray_checkbox.setChecked(self.settings.tray_on_close)
        self.tray_checkbox.toggled.connect(self._set_tray_on_close)
        body.addWidget(self.tray_checkbox)
        body.addWidget(Hint(
            "Щелчок по значку открывает окно. Для выхода выберите «Выйти» в меню "
            "значка или нажмите Ctrl+Q.", card))
        pin_button = QPushButton("Закрепить значок у часов…", card)
        pin_button.setToolTip("Открыть настройки панели задач Windows и включить значок RetailCore")
        pin_button.clicked.connect(self._open_tray_settings)
        body.addWidget(pin_button, 0, Qt.AlignmentFlag.AlignLeft)
        return card

    def _set_autostart(self, checked: bool) -> None:
        try:
            autostart.set_enabled(checked)
        except OSError as error:
            with QSignalBlocker(self.autostart_checkbox):
                self.autostart_checkbox.setChecked(not checked)
            self.notify(f"Не удалось изменить автозапуск. {error}", ToastKind.ERROR)
            return
        self.start_in_tray_checkbox.setEnabled(checked)

    def _set_start_in_tray(self, checked: bool) -> None:
        self.settings.start_in_tray = checked
        self._save()

    def _set_keep_tray_icon(self, checked: bool) -> None:
        self.settings.keep_tray_icon = checked
        self._save()
        if self._on_window_changed is not None:
            self._on_window_changed()

    def _open_tray_settings(self) -> None:
        if not QDesktopServices.openUrl(QUrl("ms-settings:taskbar")):
            self.notify("Не удалось открыть параметры панели задач Windows.", ToastKind.ERROR)

    def _set_tray_on_close(self, checked: bool) -> None:
        self.settings.tray_on_close = checked
        self._save()
        if self._on_window_changed is not None:
            self._on_window_changed()

    def _mail_card(self) -> Card:
        """Ящик mail.ru: отправка файлов письмом и вложения из входящих.

        Пароль вводится здесь, но в настройки не записывается: он уходит в
        защищённое хранилище системы. Основной пароль от ящика не подходит —
        нужен отдельный «пароль для внешнего приложения», который можно
        отозвать, не меняя основной.
        """
        card = Card(self)
        body = card.body()
        body.addWidget(SectionTitle("Почта", card))
        body.addWidget(Hint(
            "Ящик mail.ru нужен, чтобы отправлять отчёты и заказы письмом прямо из "
            "программы и брать счета и прайсы из входящих. Подойдут и @inbox.ru, "
            "@list.ru, @bk.ru, и корпоративный домен на mail.ru.", card))

        form = QGridLayout()
        form.setHorizontalSpacing(Metrics.GAP)
        form.setVerticalSpacing(Metrics.GAP)
        self.mail_address_field = QLineEdit(self.settings.mail_address, card)
        self.mail_address_field.setPlaceholderText("name@mail.ru")
        self.mail_name_field = QLineEdit(self.settings.mail_sender_name, card)
        self.mail_name_field.setPlaceholderText("Имя в письмах, например: Иван Петров")
        self.mail_password_field = QLineEdit(card)
        self.mail_password_field.setEchoMode(QLineEdit.EchoMode.Password)
        form.addWidget(QLabel("Адрес", card), 0, 0)
        form.addWidget(self.mail_address_field, 0, 1)
        form.addWidget(QLabel("Подпись", card), 1, 0)
        form.addWidget(self.mail_name_field, 1, 1)
        form.addWidget(QLabel("Пароль для внешнего приложения", card), 2, 0)
        form.addWidget(self.mail_password_field, 2, 1)
        form.setColumnStretch(1, 1)
        body.addLayout(form)

        self.mail_status = Hint("", card)
        body.addWidget(self.mail_status)

        row = QHBoxLayout()
        self.mail_save_button = QPushButton("Сохранить и проверить", card)
        self.mail_save_button.setIcon(icons.icon("mail"))
        self.mail_save_button.clicked.connect(self._mail_save)
        row.addWidget(self.mail_save_button)
        self.mail_forget_button = QPushButton("Забыть пароль", card)
        self.mail_forget_button.clicked.connect(self._mail_forget)
        row.addWidget(self.mail_forget_button)
        create = QPushButton("Как создать пароль", card)
        create.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(mail.APP_PASSWORD_URL)))
        row.addWidget(create)
        row.addStretch(1)
        body.addLayout(row)
        self._mail_refresh_status()
        return card

    def _mail_refresh_status(self) -> None:
        address = self.settings.mail_address
        has_password = bool(address and mail.secret.load(address))
        self.mail_password_field.setPlaceholderText(
            "сохранён — вводить заново не нужно" if has_password
            else "создаётся в настройках mail.ru → Безопасность")
        self.mail_forget_button.setEnabled(has_password)
        if has_password:
            tail = "" if mail.secret.persistent() else (
                " Пароль хранится до закрытия программы: на этой системе "
                "безопасного хранилища нет.")
            self.mail_status.setText(f"Подключён ящик {address}.{tail}")
        else:
            self.mail_status.setText("Почта не подключена.")

    def _mail_save(self) -> None:
        address = self.mail_address_field.text().strip()
        if not mail.is_address(address):
            self.notify("Введите адрес ящика целиком, например name@mail.ru", ToastKind.WARNING)
            return
        password = self.mail_password_field.text() or mail.secret.load(address)
        if not password:
            self.notify("Введите пароль для внешнего приложения", ToastKind.WARNING)
            return
        name = self.mail_name_field.text().strip()
        box = mail.Mailbox(address, password, name)
        self.mail_save_button.setEnabled(False)
        self.mail_status.setText("Проверяю вход в ящик…")
        run_task(mail.verify, box,
                 on_result=lambda _=None: self._mail_verified(box),
                 on_error=self._mail_rejected)

    def _mail_verified(self, box: mail.Mailbox) -> None:
        previous = self.settings.mail_address
        if previous and previous.lower() != box.address.lower():
            mail.secret.forget(previous)
        self.settings.mail_address = box.address
        self.settings.mail_sender_name = box.name
        self.settings.save()
        mail.secret.save(box.address, box.password)
        self.mail_password_field.clear()
        self.mail_save_button.setEnabled(True)
        self._mail_refresh_status()
        self.notify("Почта подключена", ToastKind.SUCCESS)

    def _mail_rejected(self, message: str) -> None:
        self.mail_save_button.setEnabled(True)
        self._mail_refresh_status()
        self.notify(message, ToastKind.ERROR)

    def _mail_forget(self) -> None:
        if address := self.settings.mail_address:
            mail.secret.forget(address)
        self.mail_password_field.clear()
        self._mail_refresh_status()
        self.notify("Пароль почты удалён с этого компьютера", ToastKind.INFO)

    def _updates_card(self) -> Card:
        card = Card(self)
        body = card.body()
        body.addWidget(SectionTitle("Обновления", card))
        body.addWidget(Hint(f"Установлена версия {__version__}.", card))

        auto_check = QCheckBox("Проверять обновления автоматически", card)
        auto_check.setChecked(self.settings.update_check_auto)
        auto_check.toggled.connect(self._set_update_check_auto)
        body.addWidget(auto_check)

        auto_download = QCheckBox("Загружать обновления автоматически", card)
        auto_download.setChecked(self.settings.update_download_auto)
        auto_download.toggled.connect(self._set_update_download_auto)
        body.addWidget(auto_download)

        show_changelog = QCheckBox("Показывать описание новых версий", card)
        show_changelog.setChecked(self.settings.update_show_changelog)
        show_changelog.toggled.connect(self._set_update_show_changelog)
        body.addWidget(show_changelog)

        if self._check_updates is not None:
            check_now = QPushButton("Проверить сейчас", card)
            check_now.clicked.connect(self._check_updates)
            body.addWidget(check_now, 0, Qt.AlignmentFlag.AlignLeft)
        return card

    def _changelog_card(self) -> Card:
        """Журнал изменений: что выходило в каждой версии.

        Окно «Что нового» показывается один раз, при первом запуске версии, и
        закрывается не читая. Потом вопрос «а когда появилась аналитика по
        чекам» задать было некому — теперь его можно прочитать здесь.
        """
        card = Card(self)
        body = card.body()
        body.addWidget(SectionTitle("Журнал изменений", card))
        found = changelog.bundled_releases()
        body.addWidget(Hint(
            f"Что выходило в каждой версии, от новой к старой. Версий в журнале: "
            f"{len(found)}." if found else "Журнал изменений в этой сборке не найден.",
            card))
        self.changelog_view = QTextBrowser(card)
        self.changelog_view.setOpenLinks(False)
        self.changelog_view.setMinimumHeight(380)
        self.changelog_view.setHtml(_changelog_html(found, __version__))
        body.addWidget(self.changelog_view)
        return card

    def show_mapping(self, sheet: Sheet) -> None:
        """Показывает распознанные колонки активного файла и позволяет их поправить."""
        self._mapping_sheet = sheet
        self._clear_mapping()
        self._mapping_hint.setText(
            f"Файл: {sheet.path}  ·  лист «{sheet.sheet_name}»  ·  заголовок в строке {sheet.header_row + 1}")

        self._mapping_grid.addWidget(_column_label("Колонка", self), 0, 0)
        self._mapping_grid.addWidget(_column_label("Заголовок", self), 0, 1)
        self._mapping_grid.addWidget(_column_label("Роль", self), 0, 2)
        self._mapping_grid.setColumnStretch(1, 1)

        overrides = self.settings.overrides_for(sheet.path)
        for row, column in enumerate(sheet.columns, start=1):
            self._mapping_grid.addWidget(QLabel(column.letter, self), row, 0)
            title = QLabel(column.title, self)
            title.setStyleSheet(f"color: {Palette.TEXT_MUTED};")
            self._mapping_grid.addWidget(title, row, 1)

            combo = SelectBox(self)
            # В данные элемента кладётся значение роли, а не сама роль: FieldRole
            # унаследован от str, и Qt возвращает из currentData() обычную
            # строку, теряя тип. Роль восстанавливается при чтении.
            for role in FieldRole:
                combo.addItem(role.title, role.value)
            current = overrides.get(column.index, column.role)
            combo.setCurrentIndex(list(FieldRole).index(current))
            combo.currentIndexChanged.connect(
                lambda _, index=column.index, box=combo: self._set_override(index, box.currentData()))
            self._mapping_grid.addWidget(combo, row, 2)
            self._mapping_boxes.append((column.index, combo))

    def _clear_mapping(self) -> None:
        self._mapping_boxes.clear()
        while self._mapping_grid.count():
            item = self._mapping_grid.takeAt(0)
            if widget := item.widget():
                widget.deleteLater()

    # --- обработчики ----------------------------------------------------------

    def _toggle_role(self, role: FieldRole, checked: bool) -> None:
        if checked:
            self.settings.search.roles.add(role)
        else:
            self.settings.search.roles.discard(role)
        self._save()

    def _set_weight(self, role: FieldRole, value: float) -> None:
        self.settings.search.weights[role] = value
        self._save()

    def _set_all_roles(self, checked: bool) -> None:
        for box in self._role_boxes.values():
            box.setChecked(checked)

    def _restore_defaults(self) -> None:
        for role, box in self._role_boxes.items():
            box.setChecked(role in DEFAULT_SEARCH_ROLES)
        for role, spin in self._weight_boxes.items():
            spin.setValue(DEFAULT_WEIGHTS.get(role, 0.5))
        for role, box in self._fill_boxes.items():
            box.setChecked(role in DEFAULT_FILL_ROLES)
        self.fuzzy_box.setChecked(True)
        self.fuzzy_threshold.setValue(75)
        self.min_score.setValue(35)
        self.volume_box.setChecked(True)
        self.tolerance.setValue(5)
        self.match_threshold.setValue(72)
        self.auto_accept.setValue(90)
        self.notify("Настройки сброшены к значениям по умолчанию", ToastKind.INFO)

    def _set_fuzzy(self, checked: bool) -> None:
        self.settings.search.fuzzy_enabled = checked
        self._save()

    def _set_fuzzy_threshold(self, value: float) -> None:
        self.settings.search.fuzzy_threshold = value
        self._save()

    def _set_min_score(self, value: float) -> None:
        self.settings.search.min_score = value
        self._save()

    def _set_enforce_volume(self, checked: bool) -> None:
        self.settings.match.enforce_volume = checked
        self._save()
        if not checked:
            self.notify("Проверка объёма отключена — результаты требуют внимательной сверки", ToastKind.WARNING)

    def _set_tolerance(self, value: float) -> None:
        self.settings.match.volume_tolerance = value / 100.0
        self._save()

    def _set_match_threshold(self, value: float) -> None:
        self.settings.match.fuzzy_threshold = value
        self._save()

    def _set_auto_accept(self, value: float) -> None:
        self.settings.match.auto_accept = value
        self._save()

    def _toggle_fill(self, role: FieldRole, checked: bool) -> None:
        if checked and role not in self.settings.fill_roles:
            self.settings.fill_roles.append(role)
        elif not checked and role in self.settings.fill_roles:
            self.settings.fill_roles.remove(role)
        self._save()

    def _set_overwrite(self, checked: bool) -> None:
        self.settings.overwrite_filled = checked
        self._save()

    def _set_override(self, index: int, role: object) -> None:
        """Роль приходит из выпадающего списка строкой — приведение делает AppSettings."""
        if self._mapping_sheet is None:
            return
        path = self._mapping_sheet.path
        overrides = dict(self.settings.overrides_for(path))
        overrides[index] = role
        self.settings.set_overrides(path, overrides)
        self._save()

    def _set_snapshots(self, checked: bool) -> None:
        self.settings.snapshots_enabled = checked
        self._save()
        if not checked:
            self.notify("Новые загрузки больше не сохраняются в историю", ToastKind.WARNING)

    def _set_update_check_auto(self, checked: bool) -> None:
        self.settings.update_check_auto = checked
        self._save()

    def _set_update_download_auto(self, checked: bool) -> None:
        self.settings.update_download_auto = checked
        self._save()

    def _set_update_show_changelog(self, checked: bool) -> None:
        self.settings.update_show_changelog = checked
        self._save()

    def _save(self) -> None:
        self.settings.save()


def _spin(parent: QWidget, minimum: float, maximum: float, value: float,
          step: float, decimals: int) -> DecimalInput:
    box = DecimalInput(parent)
    box.setRange(minimum, maximum)
    box.setSingleStep(step)
    box.setDecimals(decimals)
    box.setValue(value)
    box.setFixedWidth(96)
    return box


def _column_label(text: str, parent: QWidget) -> QLabel:
    label = QLabel(text, parent)
    label.setStyleSheet(f"color: {Palette.TEXT_FAINT}; font-size: 11px; font-weight: 600;")
    label.setAlignment(Qt.AlignmentFlag.AlignLeft)
    return label


def _changelog_html(found: list[changelog.Release], current: str) -> str:
    """Журнал для показа: версия заголовком, пункты списком.

    Текст пунктов экранируется: в описаниях встречаются «<» и «&» — «сумма
    < 0», «Z&R», — и без экранирования они съели бы часть строки как разметку.
    """
    if not found:
        return ""
    parts = []
    for release in found:
        mark = (f' <span style="color:{Palette.SUCCESS}; font-weight:600;">'
                "· установлена</span>" if release.version == current else "")
        items = "".join(f"<li style='margin-bottom:4px;'>{escape(line)}</li>"
                        for line in release.lines)
        parts.append(
            f"<h3 style='color:{Palette.PRIMARY}; margin:14px 0 6px 0;'>"
            f"Версия {escape(release.version)}{mark}</h3>"
            f"<ul style='margin-top:0; color:{Palette.TEXT};'>{items}</ul>")
    return "".join(parts)
