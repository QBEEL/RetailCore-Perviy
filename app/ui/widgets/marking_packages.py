"""Состав упаковки по свежим сведениям ЧЗ и действия с ней."""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDialog, QFormLayout, QHBoxLayout, QHeaderView,
    QLabel, QListWidget, QMessageBox, QPushButton, QVBoxLayout, QWidget,
)

from ...core.marking import disband_approval, reaggregation
from ...core.marking.models import (
    SET_PACKAGE_TYPES, CodeInfo, Contour, Operation, OperationStatus, PermitState,
)
from ..tasks import run_task
from ..theme import Metrics, Palette
from .common import Card, Hint, SectionTitle
from .marking_dialogs import permit_color
from .table import Column, DataTable


def _permit_title(info: CodeInfo) -> str:
    state = info.permit_state
    return "Сведения не получены" if state is PermitState.UNKNOWN else state.title


def _permit_foreground(info: CodeInfo) -> QColor | None:
    return QColor(color) if (color := permit_color(info)) else None


class PackagesDialog(QDialog):
    journal_changed = Signal()

    def __init__(self, codes: tuple[str, ...], contour: Contour, inn: str,
                 thumbprint: str, parent: QWidget, *, read_only: bool = False) -> None:
        super().__init__(parent)
        self.setWindowTitle("Набор или упаковка в ЧЗ")
        self.resize(920, 540)
        self.codes = codes
        self.contour = contour
        self.inn = inn
        self.thumbprint = thumbprint
        self.read_only = read_only
        self._busy = False
        self._location = reaggregation.PackageLocation({}, {}, {}, ())

        layout = QVBoxLayout(self)
        layout.setContentsMargins(Metrics.PAD, Metrics.PAD, Metrics.PAD, Metrics.PAD)
        layout.setSpacing(Metrics.GAP)
        self.chooser = QComboBox(self)
        self.chooser.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.chooser.currentIndexChanged.connect(self._show_package)
        self.chooser.hide()
        layout.addWidget(self.chooser)

        self.summary = Card(self, shadow=False)
        self.kind = Hint("", self.summary)
        self.summary.body().addWidget(self.kind)
        self.product = SectionTitle("", self.summary)
        self._selectable(self.product)
        self.summary.body().addWidget(self.product)
        self._summary_form = QFormLayout()
        self._summary_form.setHorizontalSpacing(Metrics.PAD)
        self._summary_form.setVerticalSpacing(6)
        self.package_code = QLabel(self.summary)
        self.state = QLabel(self.summary)
        self.owner = QLabel(self.summary)
        self.parent_code = QLabel(self.summary)
        for label, value in (("Код упаковки", self.package_code), ("Статус", self.state),
                             ("Владелец", self.owner), ("Родительская упаковка", self.parent_code)):
            self._selectable(value)
            self._summary_form.addRow(label, value)
        self.summary.body().addLayout(self._summary_form)
        layout.addWidget(self.summary)
        self.summary.hide()

        self.contents = QWidget(self)
        body = QVBoxLayout(self.contents)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(6)
        self.contents_title = SectionTitle("", self.contents)
        body.addWidget(self.contents_title)
        self.contents_table = DataTable([
            Column("Товар", lambda item: item.product_name or "Название не получено", width=290),
            Column("Код маркировки", lambda item: item.code, width=270),
            Column("Статус РД", _permit_title, width=205, color=_permit_foreground,
                   tip="Статус разрешительной документации"),
        ], self.contents)
        self.contents_table.setAccessibleName("Вложения по данным Честного Знака")
        header = self.contents_table.horizontalHeader()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        body.addWidget(self.contents_table, 1)
        self.contents_note = Hint("", self.contents)
        self._selectable(self.contents_note)
        body.addWidget(self.contents_note)
        layout.addWidget(self.contents, 1)
        self.contents.hide()

        self.removal_label = SectionTitle("Вложения для изъятия", self)
        self.removal_label.hide()
        layout.addWidget(self.removal_label)
        self.selection = QListWidget(self)
        self.selection.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.selection.itemSelectionChanged.connect(self._sync_removal)
        self.selection.setMaximumHeight(110)
        self.selection.hide()
        layout.addWidget(self.selection)
        self.message = Hint("", self)
        self._selectable(self.message)
        layout.addWidget(self.message)
        layout.addStretch()

        actions = QHBoxLayout()
        actions.addStretch()
        self.action = QPushButton(self)
        self.action.setObjectName("Danger")
        self.action.setAutoDefault(False)
        self.action.clicked.connect(self._submit)
        self.action.hide()
        actions.addWidget(self.action)
        self.close_button = QPushButton("Закрыть", self)
        self.close_button.clicked.connect(self.reject)
        actions.addWidget(self.close_button)
        layout.addLayout(actions)

    @staticmethod
    def _selectable(label: QLabel) -> None:
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        label.setWordWrap(True)

    def open(self) -> None:
        self._set_busy(True)
        self.message.setText(f"Получаем актуальный состав из ЧЗ · {self.contour.title}")
        super().open()
        run_task(reaggregation.locate, self.codes, self.inn, self.thumbprint, self.contour,
                 on_result=self._located, on_error=self._lookup_failed)

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self.chooser.setEnabled(not busy)
        self.selection.setEnabled(not busy)
        self.close_button.setEnabled(not busy)
        if busy:
            self.action.setEnabled(False)

    def reject(self) -> None:
        if not self._busy:
            super().reject()

    def closeEvent(self, event) -> None:
        if self._busy:
            event.ignore()
        else:
            super().closeEvent(event)

    def _located(self, outcome: reaggregation.PackageLocation) -> None:
        self._location = outcome
        self._set_busy(False)
        for package in outcome.linked:
            info = outcome.packages.get(package)
            label = f"{info.product_name} · {package}" if info and info.product_name else package
            self.chooser.addItem(label, package)
        self.chooser.setVisible(len(outcome.linked) > 1)
        messages = []
        if not outcome.linked and len(outcome.unconfirmed) < len(self.codes):
            messages.append("По актуальным данным ЧЗ у найденных кодов нет родительской упаковки.")
        if outcome.unconfirmed:
            messages.append("ЧЗ не подтвердил сведения о кодах\n" + "\n".join(outcome.unconfirmed))
        if outcome.contents_error:
            messages.append(f"Не удалось загрузить часть сведений о вложениях. {outcome.contents_error}")
        self.message.setText("\n\n".join(messages))

    def _lookup_failed(self, message: str) -> None:
        self._set_busy(False)
        self.chooser.hide()
        self.message.setText(f"Не удалось проверить упаковку в ЧЗ. {message}")

    def _show_package(self) -> None:
        package = self.chooser.currentData()
        if not package:
            return
        info = self._location.packages.get(package, CodeInfo())
        linked = self._location.linked[package]
        self.action.hide()
        self.removal_label.hide()
        self.selection.hide()
        self.selection.clear()

        confirmed = info.found and info.valid
        package_type = reaggregation.package_type(info)
        is_set = confirmed and package_type in SET_PACKAGE_TYPES
        kind = "Набор (КИН)" if is_set else {
            "BOX": "Транспортная упаковка (КИТУ)", "GROUP": "Групповая упаковка (КИГУ)",
        }.get(package_type, package_type or "Упаковка")
        self.kind.setText(f"{kind} · {self.contour.title}")
        self.product.setText(info.product_name or "Название упаковки не получено")
        self.package_code.setText(package)
        self.state.setText(info.state.title if confirmed else "Сведения не подтверждены")
        owner = " · ".join(filter(None, (info.owner_name, f"ИНН {info.owner_inn}" if info.owner_inn else "")))
        self.owner.setText(owner or "—")
        self.parent_code.setText(info.parent_code)
        self._summary_form.setRowVisible(self.parent_code, bool(info.parent_code))
        self.summary.show()

        children = info.children if confirmed else ()
        selected = set(linked)
        self.contents_table.model_.set_row_tint(
            lambda item: QColor(Palette.PRIMARY_SOFT) if item.code in selected else None)
        attachments = []
        for code in children:
            item = self._location.contents.get(code)
            attachments.append(item if item and item.found and item.valid else CodeInfo(code=code))
        self.contents_table.set_items(attachments)
        self.contents_table.setVisible(bool(children))
        self.contents_title.setText(f"Состав набора · {len(children)}" if is_set
                                    else f"Вложения · {len(children)}")
        self.contents.show()
        lines = []
        if not confirmed:
            lines.append("ЧЗ не подтвердил сведения об упаковке.")
        elif not children:
            lines.append("ЧЗ не вернул список вложений.")
        missing = selected.difference(children)
        if missing:
            label = ("ЧЗ указал эту упаковку для кодов, которых нет в списке вложений"
                     if confirmed else "Проверяемые коды")
            lines.append("\n".join((label, *sorted(missing))))

        if confirmed and self.read_only:
            lines.append("Отправка недоступна для текущего черновика. Проверьте ИНН и журнал.")
        elif confirmed and reaggregation.is_set(info):
            problem = reaggregation.disband_problem(info, linked, self.inn)
            if problem:
                lines.append(problem)
            else:
                self.action.setText("Расформировать набор…")
                self.action.setEnabled(True)
                self.action.show()
        elif confirmed and package_type == "BOX" and not missing and linked:
            self.selection.addItems(linked)
            self.removal_label.show()
            self.selection.show()
            self.action.setText("Изъять выбранные коды…")
            self.action.setEnabled(False)
            self.action.show()
        self.contents_note.setText("\n\n".join(lines))
        self.contents_note.setVisible(bool(lines))

    def _sync_removal(self) -> None:
        if self.selection.isVisible() and not self._busy:
            self.action.setEnabled(bool(self.selection.selectedItems()))

    def _submit(self) -> None:
        if self._busy or self.read_only or self.action.isHidden() or not self.action.isEnabled():
            return
        package = self.chooser.currentData()
        info = self._location.packages[package]
        is_set = reaggregation.is_set(info)
        if is_set:
            task = disband_approval.send_one
            codes = tuple(self._location.linked[package])
            args = (package, codes, info)
            title = "Расформировать набор"
            effect = f"Будут освобождены все вложения ({len(info.children)})."
            effect += "\nДля отправки требуется одобрение администратора в RetailCore."
        else:
            task = reaggregation.send
            codes = tuple(item.text() for item in self.selection.selectedItems())
            args = (package, codes)
            title = "Изъять коды из упаковки"
            effect = f"Выбрано вложений для изъятия: {len(codes)}."

        confirm = QMessageBox(self)
        confirm.setWindowTitle(title)
        confirm.setTextFormat(Qt.TextFormat.PlainText)
        confirm.setText(f"{package}\n{effect}\n\nИНН {self.inn} · {self.contour.title}")
        confirm.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
        confirm.button(QMessageBox.StandardButton.Yes).setText(
            "Продолжить" if is_set else "Подписать и отправить")
        confirm.setDefaultButton(QMessageBox.StandardButton.Cancel)
        if confirm.exec() != QMessageBox.StandardButton.Yes:
            return
        self._set_busy(True)
        self.message.setText("Сверяем состав, подписываем и отправляем документ в ЧЗ…")
        run_task(task, *args, self.inn, self.thumbprint, self.contour,
                 on_result=self._submitted, on_error=self._submit_failed)

    def _submitted(self, operation: Operation | None) -> None:
        if operation is None:
            self._set_busy(False)
            self._show_package()
            self.message.setText(disband_approval.WAITING)
            return
        if operation.status is OperationStatus.DONE:
            result = "ЧЗ подтвердил операцию. Повторите проверку кодов для обновления сведений."
        elif operation.status.pending:
            result = "Результат пока неизвестен. Проверьте документ в журнале или кабинете ЧЗ."
        else:
            result = "ЧЗ не подтвердил операцию."
        lines = [result, f"Документ {operation.document_id}" if operation.document_id else "", operation.error]
        self._finish_submission("\n".join(line for line in lines if line))

    def _submit_failed(self, message: str) -> None:
        self._finish_submission(message)

    def _finish_submission(self, message: str) -> None:
        self._set_busy(False)
        self.action.hide()
        self.removal_label.hide()
        self.selection.hide()
        self.chooser.setEnabled(False)
        self.message.setText(message)
        self.journal_changed.emit()
