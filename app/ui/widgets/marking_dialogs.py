"""Диалоги маркировки: под какой организацией входить и чем товар приходуется.

Общее у них одно: программа не решает за человека там, где ошибка незаметна.
Вход не под той организацией и коды, заведённые чужой номенклатуре, выясняются
много позже — поэтому оба решения спрашиваются окном, а ответ запоминается,
чтобы спрашивать во второй раз не пришлось.

Сертификат по машиночитаемой доверенности действует за нескольких участников
оборота, и система не выбирает за нас: на вход без ИНН боевой контур отвечает
«Невозможно однозначно определить под какой организацией выполняется
авторизация. Укажите запросе INN».

Поэтому выбор спрашивается окном, а сделанный выбор запоминается: набирать ИНН
руками при каждом входе никто не станет. Ввод руками при этом остаётся —
список организаций отдаёт ГИС МТ, и когда она недоступна, вход не должен
упираться в невозможность назвать ИНН.
"""
from __future__ import annotations

import json
from typing import Sequence

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ...core.marking import CodeInfo, Organisation, PermitState
from ...core.marking.catalog import technical_card_blocked
from ...core.marking.return_to_circulation import eligible
from .. import icons
from ..theme import Metrics, Palette
from .common import Hint, SectionTitle

# Длина ИНН: у организации десять знаков, у предпринимателя двенадцать.
INN_LENGTHS = (10, 12)

# Сколько строк номенклатуры показывать по поиску. Список в тысячу строк не
# помогает выбрать, а сообщение «уточните запрос» — помогает.
MAX_FOUND = 200


class OrganisationDialog(QDialog):
    """Выбор участника оборота, под которым выполняется вход."""

    def __init__(
        self,
        organisations: Sequence[Organisation],
        current_inn: str = "",
        parent: QWidget | None = None,
        note: str = "",
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Организация")
        self.setMinimumWidth(520)
        self._known = list(organisations)
        self.refresh_wanted = False
        self._build(note)
        self._fill(current_inn)

    # --- разметка ---------------------------------------------------------------

    def _build(self, note: str) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(Metrics.PAD, Metrics.PAD, Metrics.PAD, Metrics.PAD)
        root.setSpacing(Metrics.GAP)

        root.addWidget(SectionTitle("Под какой организацией входить", self))
        root.addWidget(Hint(
            "Сертификат действует за нескольких участников оборота, и система не "
            "выбирает за вас. Выбранная организация запомнится — следующий вход "
            "пройдёт без этого окна.", self))
        if note:
            problem = Hint(note, self)
            problem.setStyleSheet(f"color: {Palette.WARNING};")
            root.addWidget(problem)

        self.list = QListWidget(self)
        self.list.itemDoubleClicked.connect(lambda _: self.accept())
        self.list.currentRowChanged.connect(self._sync_buttons)
        root.addWidget(self.list, 1)

        manual = QHBoxLayout()
        manual.setSpacing(9)
        self.inn = QLineEdit(self)
        self.inn.setPlaceholderText("ИНН — 10 или 12 цифр")
        self.inn.setMaxLength(12)
        self.inn.setMaximumWidth(180)
        self.name = QLineEdit(self)
        self.name.setPlaceholderText("Название — например, ИП Иванов И. И.")
        self.add_button = QPushButton("Добавить", self)
        self.add_button.setIcon(icons.icon("plus"))
        self.add_button.clicked.connect(self.add_manually)
        self.inn.returnPressed.connect(self.add_manually)
        self.name.returnPressed.connect(self.add_manually)
        manual.addWidget(self.inn)
        manual.addWidget(self.name, 1)
        manual.addWidget(self.add_button)
        root.addLayout(manual)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            parent=self)
        self.ok_button = buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.ok_button.setText("Войти")
        self.ok_button.setObjectName("Primary")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Отмена")
        # Спросить систему заново — обращение к закрытому ключу, поэтому это
        # отдельное решение пользователя, а не то, что окно делает само при
        # каждом открытии.
        refresh = buttons.addButton("Спросить систему",
                                    QDialogButtonBox.ButtonRole.ResetRole)
        refresh.clicked.connect(self._ask_again)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    # --- список -----------------------------------------------------------------

    def _fill(self, current_inn: str) -> None:
        self.list.clear()
        for organisation in self._known:
            item = QListWidgetItem(organisation.title, self.list)
            item.setData(Qt.ItemDataRole.UserRole, organisation)
        if current_inn:
            for row, organisation in enumerate(self._known):
                if organisation.inn == current_inn:
                    self.list.setCurrentRow(row)
                    break
        if self.list.currentRow() < 0 and self._known:
            self.list.setCurrentRow(0)
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        self.ok_button.setEnabled(self.list.currentRow() >= 0)

    def add_manually(self) -> None:
        """Добавляет организацию, названную руками.

        Проверяется только длина и то, что это цифры: правильность ИНН выяснит
        сама система, а придумывать здесь свою проверку — значит однажды не
        пустить пользователя с верным номером.
        """
        inn = self.inn.text().strip()
        if not inn.isdigit() or len(inn) not in INN_LENGTHS:
            self.inn.setFocus()
            self.inn.selectAll()
            return
        if any(organisation.inn == inn for organisation in self._known):
            self._select(inn)
            return
        self._known.append(Organisation(inn=inn, name=self.name.text().strip()))
        self.inn.clear()
        self.name.clear()
        self._fill(inn)

    def _select(self, inn: str) -> None:
        for row, organisation in enumerate(self._known):
            if organisation.inn == inn:
                self.list.setCurrentRow(row)
                return

    def _ask_again(self) -> None:
        self.refresh_wanted = True
        self.accept()

    # --- результат ---------------------------------------------------------------

    @property
    def chosen(self) -> Organisation | None:
        item = self.list.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    @property
    def organisations(self) -> list[Organisation]:
        """Список вместе с добавленным вручную — его запоминает вкладка."""
        return list(self._known)


class OrderConfirmDialog(QDialog):
    """Подтверждение заказа кодов — единственной операции, которая тратит деньги.

    Спрашивается всегда, а не только в боевом контуре: в песочнице ошибка
    ничего не стоит, но привычка нажимать «Заказать» не глядя вырабатывается
    именно там, а срабатывает потом в бою.

    Показывается ровно то, что уйдёт в запрос: контур, способ выпуска, товары и
    общее количество. Проверять сводку глазами человек может только по ней, а
    не по полям, разбросанным по карточке.
    """

    def __init__(self, request, contour, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Заказ кодов маркировки")
        self.setModal(True)
        self.setMinimumWidth(520)
        self._build(request, contour)

    def _build(self, request, contour) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(Metrics.PAD, Metrics.PAD, Metrics.PAD, Metrics.PAD)
        root.setSpacing(Metrics.GAP)

        root.addWidget(SectionTitle(
            f"Заказать {request.total} кодов · {contour.title}"))

        # Список прокручивается: заказывают десятки товаров, и окно во всю
        # высоту экрана с кнопкой подтверждения за краем — худшее, что можно
        # сделать с решением, которое нельзя отменить.
        rows = QPlainTextEdit(self)
        rows.setReadOnly(True)
        descriptions = []
        for line in request.lines:
            text = f"{line.gtin} — {line.quantity} шт."
            if line.cis_type == "SET":
                text += " · Набор (КИН)"
            if request.perfumery_remark_order and line.producer.strip():
                text += f" · ИНН владельца карточки {line.producer.strip()}"
            descriptions.append(text)
        rows.setPlainText("\n".join(descriptions))
        font = rows.font()
        font.setPointSize(font.pointSize() + 2)
        rows.setFont(font)
        rows.setMinimumHeight(90)
        rows.setMaximumHeight(280)
        root.addWidget(rows)

        root.addWidget(Hint(f"Способ выпуска: {request.method.title}. "
                            f"Товарная группа: {request.product_group}. "
                            f"Контактное лицо: {request.contact}."))

        warning = Hint(
            "Коды будут выпущены в настоящей системе и оплачены по договору с "
            "ЦРПТ. Отменить заказ нельзя — неиспользованные коды просто "
            "останутся в буфере до конца его срока."
            if contour.value == "production" else
            "Песочница: коды ненастоящие и денег не стоят.")
        if contour.value == "production":
            warning.setStyleSheet(f"color: {Palette.DANGER};")
        root.addWidget(warning)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                   | QDialogButtonBox.StandardButton.Cancel)
        confirm = buttons.button(QDialogButtonBox.StandardButton.Ok)
        confirm.setText(f"Заказать {request.total}")
        confirm.setIcon(icons.icon("run"))
        # Кнопка подтверждения намеренно не назначена кнопкой по умолчанию:
        # Enter, нажатый по привычке, не должен заказывать коды.
        confirm.setAutoDefault(False)
        cancel = buttons.button(QDialogButtonBox.StandardButton.Cancel)
        cancel.setText("Отмена")
        cancel.setDefault(True)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)


class CodeInfoDialog(QDialog):
    """Всё, что известно о коде: товар, владелец, состояние и ответ ГИС МТ.

    В таблице проверки названия и замечания обрезаются по ширине колонки, а код
    показан сокращённо. Окно по двойному щелчку отдаёт то же без обрезки, чтобы
    код можно было прочитать и скопировать целиком.

    Здесь же — что с кодом можно сделать дальше. Окно само ничего не выполняет:
    оно запоминает выбор в `action` и закрывается, а печатает, переносит на
    вкладку вывода или готовит перемаркировку страница — у неё есть вход,
    контур и блоки кодов.
    """

    PRINT = "print"
    REMARK = "remark"
    WITHDRAW = "withdraw"
    RETURN = "return"
    TECHNICAL_CARD = "technical_card"
    PACKAGE = "package"

    def __init__(self, info: CodeInfo, parent: QWidget | None = None, *,
                 print_blocked: str = "") -> None:
        """`print_blocked` — почему этикетку напечатать нельзя; пусто — можно."""
        super().__init__(parent)
        self.setWindowTitle("Информация о коде")
        self.setMinimumWidth(560)
        self.action = ""
        self._print_blocked = print_blocked
        self._build(info)

    def _choose(self, action: str) -> None:
        self.action = action
        self.accept()

    def _build(self, info: CodeInfo) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(Metrics.PAD, Metrics.PAD, Metrics.PAD, Metrics.PAD)
        root.setSpacing(Metrics.GAP)
        root.addWidget(SectionTitle(info.product_name or "Название товара неизвестно"))

        owner = info.owner_name or "—"
        if info.owner_inn:
            owner = f"{owner} (ИНН {info.owner_inn})"
            if not info.ours:
                owner += " · чужой"
        expires = info.expires_at.strftime("%d.%m.%Y") if info.expires_at else "—"
        rows = (
            ("Состояние", info.state.title),
            ("GTIN", info.gtin or "—"),
            ("Серийный номер", info.serial or "—"),
            ("Владелец", owner),
            ("Срок годности", expires),
            ("Разрешительные документы", permits_text(info)),
            ("Замечания", "\n".join(info.remarks) or "—"),
            ("Код", info.code or "—"),
            ("Родительская упаковка", info.parent_code or "—"),
        )
        form = QFormLayout()
        form.setHorizontalSpacing(Metrics.GAP)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop)
        for title, text in rows:
            value = QLabel(text, self)
            value.setWordWrap(True)
            # Код и ИНН копируют в 1С и в письма поставщику, поэтому текст
            # выделяется мышью.
            value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            form.addRow(f"{title}:", value)
        root.addLayout(form)

        if info.code:
            self.package_button = self._action_button("Где находится код…", "order", self.PACKAGE, "")
            root.addWidget(self.package_button, 0, Qt.AlignmentFlag.AlignLeft)

        if info.raw:
            root.addWidget(Hint("Ответ «Честного ЗНАКа» как он пришёл:", self))
            answer = QPlainTextEdit(self)
            answer.setReadOnly(True)
            answer.setPlainText(json.dumps(info.raw, ensure_ascii=False, indent=2,
                                           default=str))
            answer.setMinimumHeight(140)
            root.addWidget(answer, 1)

        actions = QHBoxLayout()
        actions.setSpacing(9)
        self.print_button = self._action_button(
            "Печатать", "export", self.PRINT, self._print_blocked)
        self.remark_button = self._action_button(
            "Перемаркировка…", "refresh", self.REMARK,
            "" if info.gtin else "Код не разобран: неизвестен товар")
        if eligible(info, info.our_inn):
            self.return_button = self._action_button(
                "Вернуть в оборот…", "refresh", self.RETURN, "")
            operation_button = self.return_button
        else:
            self.withdraw_button = self._action_button(
                "Вывод из оборота…", "trash", self.WITHDRAW,
                "" if info.state.sellable else
                "Код не в обороте: выводить из оборота нечего")
            operation_button = self.withdraw_button
        technical_card_error = technical_card_blocked(info)
        self.technical_card_button = self._action_button(
            "Техническая карточка…", "order", self.TECHNICAL_CARD,
            technical_card_error)
        actions.addWidget(self.print_button)
        actions.addWidget(self.remark_button)
        actions.addWidget(operation_button)
        actions.addWidget(self.technical_card_button)
        actions.addStretch(1)
        close = QPushButton("Закрыть", self)
        close.clicked.connect(self.reject)
        actions.addWidget(close)
        if info.found and technical_card_error:
            root.addWidget(Hint(technical_card_error, self))
        root.addLayout(actions)

    def _action_button(self, title: str, icon: str, action: str,
                       blocked: str) -> QPushButton:
        """Кнопка действия; если действие невозможно, подсказка говорит почему."""
        button = QPushButton(title, self)
        button.setIcon(icons.icon(icon))
        button.setAutoDefault(False)
        button.setEnabled(not blocked)
        if blocked:
            button.setToolTip(blocked)
        button.clicked.connect(lambda _checked=False: self._choose(action))
        return button


def permit_color(info: CodeInfo) -> str:
    state = info.permit_state
    if state is PermitState.VALID:
        return Palette.SUCCESS
    if state in (PermitState.MISSING, PermitState.INVALID):
        return Palette.DANGER
    if state.troubled or state is PermitState.SET_CONTENTS:
        return Palette.WARNING
    return ""


def permits_text(info: CodeInfo) -> str:
    """Разрешительные документы кода одним текстом: для карточки и подсказки."""
    state = info.permit_state
    if state is PermitState.SET_CONTENTS:
        return "\n".join([state.title, *(doc.title for doc in info.permits or [])])
    if state is PermitState.UNKNOWN:
        return "сведения не получены — проверьте код заново"
    if state is PermitState.EXEMPT:
        return f"не требуются: {info.permit_exempt}"
    if state is PermitState.MISSING:
        return ("нет. 1С не примет товар («Некорректный статус РД»). Внести РД "
                "в код может только тот, кто вводил его в оборот, — поставщик")
    return "\n".join(doc.title for doc in info.permits or [])


class NomenclatureDialog(QDialog):
    """Выбор номенклатуры 1С для строки документа, не сошедшейся сама.

    Открывается, когда поставщик назвал товар иначе, чем он называется в базе.
    Сверху — ближайшие по названию, ниже — поиск по всей выгрузке: похожие
    угадываются не всегда, и упереться в короткий список нельзя.

    Выбранное запоминается по GTIN и больше не спрашивается. Это и есть смысл
    окна: назвать соответствие один раз, а не на каждой поставке. Поэтому же
    здесь показан GTIN — именно он, а не название, свяжет товар в следующий раз.
    """

    def __init__(self, line, catalog, parent: QWidget | None = None,
                 current_key: str = "") -> None:
        super().__init__(parent)
        self.setWindowTitle("Номенклатура 1С")
        self.setModal(True)
        self.setMinimumWidth(640)
        self._line = line
        self._catalog = catalog
        self._shown: list = []
        self._build()
        self._fill(catalog.similar(line.name), current_key)

    # --- разметка ---------------------------------------------------------------

    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(Metrics.PAD, Metrics.PAD, Metrics.PAD, Metrics.PAD)
        root.setSpacing(Metrics.GAP)

        root.addWidget(SectionTitle(self._line.title, self))
        gtin = f" · код товара {self._line.gtin}" if self._line.gtin else ""
        root.addWidget(Hint(
            f"Так этот товар назван в документе поставщика{gtin}. Выберите, чем "
            "он приходуется в 1С — выбор запомнится по коду товара и больше "
            "спрашиваться не будет.", self))

        self.search = QLineEdit(self)
        self.search.setPlaceholderText(
            "Поиск по всей номенклатуре — слово из названия или код")
        self.search.textChanged.connect(self._on_search)
        root.addWidget(self.search)

        self.list = QListWidget(self)
        self.list.itemDoubleClicked.connect(lambda _: self.accept())
        self.list.currentRowChanged.connect(self._sync_buttons)
        root.addWidget(self.list, 1)

        self.note = Hint("", self)
        root.addWidget(self.note)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            parent=self)
        self.ok_button = buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.ok_button.setText("Привязать")
        self.ok_button.setObjectName("Primary")
        self.ok_button.setIcon(icons.icon("link"))
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Отмена")
        # Снять привязку нужно там же, где её ставят: ошибочная привязка иначе
        # переживёт все последующие поставки молча.
        self.clear_button = buttons.addButton("Снять привязку",
                                              QDialogButtonBox.ButtonRole.ResetRole)
        self.clear_button.setIcon(icons.icon("unlink"))
        self.clear_button.clicked.connect(self._unlink)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    # --- список -----------------------------------------------------------------

    def _fill(self, items, current_key: str = "") -> None:
        self._shown = list(items)
        self.list.clear()
        for item in self._shown:
            entry = QListWidgetItem(f"{item.name}   ·   {item.short}", self.list)
            entry.setData(Qt.ItemDataRole.UserRole, item)
        if current_key:
            for row, item in enumerate(self._shown):
                if item.key == current_key:
                    self.list.setCurrentRow(row)
                    break
        if self.list.currentRow() < 0 and self._shown:
            self.list.setCurrentRow(0)
        self._sync_note()
        self._sync_buttons()

    def _on_search(self, text: str) -> None:
        wanted = text.strip().casefold().replace("ё", "е")
        if not wanted:
            self._fill(self._catalog.similar(self._line.name))
            return
        words = wanted.split()
        found = [item for item in self._catalog.items
                 if all(word in f"{item.name} {item.code}".casefold().replace("ё", "е")
                        for word in words)]
        self._fill(found[:MAX_FOUND])

    def _sync_note(self) -> None:
        if not self._shown:
            self.note.setText(
                "Ничего не нашлось. Если этого товара в 1С ещё нет, заведите "
                "его и перечитайте выгрузку — привязать не к чему.")
            self.note.setStyleSheet(f"color: {Palette.WARNING};")
            return
        self.note.setStyleSheet("")
        self.note.setText(
            f"Показано: {len(self._shown)}. Без поиска это ближайшие по названию."
            if not self.search.text().strip() else f"Найдено: {len(self._shown)}")

    def _sync_buttons(self) -> None:
        self.ok_button.setEnabled(self.list.currentRow() >= 0)

    def _unlink(self) -> None:
        self._cleared = True
        self.accept()

    # --- результат ---------------------------------------------------------------

    @property
    def cleared(self) -> bool:
        """Нажата ли «Снять привязку» вместо выбора."""
        return getattr(self, "_cleared", False)

    @property
    def chosen(self):
        if self.cleared:
            return None
        item = self.list.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None
