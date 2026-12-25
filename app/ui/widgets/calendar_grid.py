"""Тепловая карта сумм оплат по дням месяца с порогами из настроек."""
from __future__ import annotations

import calendar
from datetime import date, timedelta

from PySide6.QtCore import QMimeData, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QDrag, QFontMetrics, QMouseEvent, QPainter, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ...core.payments import DEFAULT_DAY_LEVELS, Day, DayLevel, Payment, WEEKDAYS
from ...core.settings import PaymentHeatmapStyle
from ..theme import Metrics, Palette, dark_mode_enabled
from . import marks

# Фон темнеет с ростом суммы. Цвет текста подобран к фону каждого уровня.
HEAT_COLORS: dict[PaymentHeatmapStyle, tuple[tuple[str, str], ...]] = {
    PaymentHeatmapStyle.BLUE: (
        ("#174271", "#e8f3ff"), ("#174271", "#bfddff"),
        ("#102e53", "#82b6f1"), (Palette.TEXT_ON_PRIMARY, "#285b9d"),
    ),
    PaymentHeatmapStyle.GREEN: (
        ("#164737", "#e8f6ee"), ("#164737", "#bbe7ce"),
        ("#103a2c", "#7bca9f"), (Palette.TEXT_ON_PRIMARY, "#236548"),
    ),
    PaymentHeatmapStyle.WARM: (
        ("#663818", "#fff0df"), ("#663818", "#fbd0a5"),
        ("#51270c", "#f3a761"), (Palette.TEXT_ON_PRIMARY, "#9b461c"),
    ),
    PaymentHeatmapStyle.GRAY: (
        ("#374151", "#f1f3f5"), ("#374151", "#d8dee5"),
        ("#233044", "#a8b4c3"), (Palette.TEXT_ON_PRIMARY, "#475569"),
    ),
}

# На тёмном фоне рост суммы читается по более ярким оттенкам. Числа и суммы
# на двух верхних уровнях используют контрастный цвет текста.
DARK_HEAT_COLORS: dict[PaymentHeatmapStyle, tuple[tuple[str, str], ...]] = {
    PaymentHeatmapStyle.BLUE: (
        ("#e5f1ff", "#293f62"), ("#e5f1ff", "#385b8c"),
        ("#111f36", "#6e9bd7"), ("#111f36", "#a4caff"),
    ),
    PaymentHeatmapStyle.GREEN: (
        ("#e3f7eb", "#254639"), ("#e3f7eb", "#326853"),
        ("#112b20", "#66ac8a"), ("#112b20", "#9adcb7"),
    ),
    PaymentHeatmapStyle.WARM: (
        ("#fff1e0", "#4e372b"), ("#fff1e0", "#744c32"),
        ("#332218", "#cc8f5e"), ("#332218", "#ffc28e"),
    ),
    PaymentHeatmapStyle.GRAY: (
        ("#f0f3f8", "#394353"), ("#f0f3f8", "#535f71"),
        ("#212a38", "#949eae"), ("#212a38", "#c5ceda"),
    ),
}

# Сторона кружка с числом дня. Нечётной она быть не должна: радиус считается
# половиной, и на нечётной кружок выходит скошенным.
DAY_BADGE = 18

DOT_SIZE = 8
DOT_STYLE = "background: {}; border: 1px solid white; border-radius: 4px;"

# Сколько цветных точек статей ДДС помещается в клетке. Больше трёх клетка
# превращалась в гирлянду, а цветов на практике два-три.
MARK_DOTS = 3

MIME_PAYMENT = "application/x-retailcore-payment"

# Роли элемента списка дня: что переносим и можно ли это переносить вообще.
ROLE_PAYMENT_ID = Qt.ItemDataRole.UserRole
ROLE_MOVABLE = Qt.ItemDataRole.UserRole + 1


def _heat_colors(style: PaymentHeatmapStyle, level: DayLevel) -> tuple[str, str]:
    if level is DayLevel.EMPTY:
        return Palette.TEXT_MUTED, Palette.SURFACE
    colors = DARK_HEAT_COLORS if dark_mode_enabled() else HEAT_COLORS
    return colors[style][level.value - 1]


def payments_count(count: int) -> str:
    """«1 оплата», «2 оплаты», «5 оплат» — число со словом в нужном падеже."""
    tail, hundred = count % 10, count % 100
    if tail == 1 and hundred != 11:
        word = "оплата"
    elif 2 <= tail <= 4 and not 12 <= hundred <= 14:
        word = "оплаты"
    else:
        word = "оплат"
    return f"{count} {word}"


def payment_mime(ids: list[int]) -> QMimeData:
    """Пакует переносимые оплаты. Их всегда список: тянуть можно и несколько."""
    payload = QMimeData()
    payload.setData(MIME_PAYMENT, ",".join(str(value) for value in ids).encode())
    return payload


def payment_ids(payload: QMimeData) -> list[int]:
    """Разбирает список оплат из переноса. Чужой формат даёт пустой список."""
    if not payload.hasFormat(MIME_PAYMENT):
        return []
    raw = bytes(payload.data(MIME_PAYMENT)).decode(errors="ignore")
    return [int(part) for part in raw.split(",") if part.strip().lstrip("-").isdigit()]


def drag_badge(count: int, widget: QWidget) -> QPixmap:
    """Ярлык под курсором: сколько оплат тянем.

    Без подписи перенос одной оплаты и перенос всего дня выглядят одинаково, а
    отменить перенос нечем — только тащить обратно.
    """
    text = payments_count(count)
    metrics = QFontMetrics(widget.font())
    width = metrics.horizontalAdvance(text) + 22
    height = metrics.height() + 12
    ratio = widget.devicePixelRatioF()
    pixmap = QPixmap(int(width * ratio), int(height * ratio))
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(Palette.PRIMARY))
    box = QRectF(0, 0, width, height)
    painter.drawRoundedRect(box, Metrics.RADIUS_SM, Metrics.RADIUS_SM)
    painter.setPen(QColor("#ffffff"))
    painter.setFont(widget.font())
    painter.drawText(box, Qt.AlignmentFlag.AlignCenter, text)
    painter.end()
    return pixmap


def money(value: float, *, short: bool = False) -> str:
    """Сумма для показа. Короткая форма — для тесных ячеек календаря."""
    if not value:
        return "—"
    if short:
        if abs(value) >= 1_000_000:
            return f"{value / 1_000_000:.1f} млн".replace(".", ",")
        if abs(value) >= 1_000:
            return f"{value / 1_000:.0f} тыс"
        return f"{value:.0f}"
    return f"{value:,.2f}".replace(",", " ").replace(".", ",")


class DayCell(QFrame):
    """Одна клетка месяца."""

    clicked = Signal(object)
    payments_dropped = Signal(object, object, bool)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.day: date | None = None
        self.data: Day | None = None
        self._style = ""
        # Стиль клетки задаётся по имени, а не селектором QFrame: QLabel в Qt —
        # наследник QFrame, и общее правило обводило рамкой каждую подпись
        # внутри, превращая клетку в россыпь пустых полей.
        self.setObjectName("DayCell")
        self.setMinimumHeight(72)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setAcceptDrops(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(7, 5, 7, 5)
        layout.setSpacing(1)

        # Число и сумма — в одной строке: раздельными они занимали две строки
        # из трёх, и на сами платежи в клетке места почти не оставалось.
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(4)

        self.number = QLabel("", self)
        self.number.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.number.setFixedSize(DAY_BADGE, DAY_BADGE)
        head.addWidget(self.number)

        # Просрочка — точкой. Цвет в клетке занят суммой дня, а красить им ещё
        # и просрочку значило бы путать «много денег» с «пропустили срок».
        self.alert = QLabel("", self)
        self.alert.setFixedSize(DOT_SIZE, DOT_SIZE)
        self.alert.setStyleSheet(DOT_STYLE.format(Palette.DANGER))
        self.alert.hide()
        head.addWidget(self.alert)

        # Правка суммы человеком — своей точкой, не красной: это не ошибка, а
        # повод присмотреться. День стал тяжелее или легче не потому, что так
        # пришло из 1С, и это должно быть видно, не открывая каждую оплату.
        self.changed = QLabel("", self)
        self.changed.setFixedSize(DOT_SIZE, DOT_SIZE)
        self.changed.setStyleSheet(DOT_STYLE.format(Palette.WARNING))
        self.changed.hide()
        head.addWidget(self.changed)

        # Цвет статьи ДДС — точкой того же размера: Маркетинг розовый, и день с
        # его оплатой виден в сетке, не открывая список. По точке на цвет.
        # Заявка из 1С без плана в приложении — точкой Palette.INFO: этого цвета
        # нет ни среди цветов статей, ни среди точек просрочки и правки суммы.
        self.unplanned = QLabel("", self)
        self.unplanned.setFixedSize(DOT_SIZE, DOT_SIZE)
        self.unplanned.setStyleSheet(DOT_STYLE.format(Palette.INFO))
        self.unplanned.hide()
        head.addWidget(self.unplanned)

        self.mark_dots: list[QLabel] = []
        for _ in range(MARK_DOTS):
            dot = QLabel("", self)
            dot.setFixedSize(DOT_SIZE, DOT_SIZE)
            dot.hide()
            head.addWidget(dot)
            self.mark_dots.append(dot)
        head.addStretch(1)

        self.total = QLabel("", self)
        head.addWidget(self.total)
        layout.addLayout(head)

        self.detail = QLabel("", self)
        self.detail.setObjectName("Hint")
        layout.addWidget(self.detail)
        layout.addStretch(1)

    def show_day(
        self,
        day: date | None,
        data: Day | None,
        *,
        levels: tuple[float, float, float] = DEFAULT_DAY_LEVELS,
        heatmap_style: PaymentHeatmapStyle = PaymentHeatmapStyle.BLUE,
        today: date | None = None,
        muted: bool = False,
    ) -> None:
        self.day = day
        self.data = data
        if day is None:
            self.number.setText("")
            self.total.setText("")
            self.detail.setText("")
            self.alert.hide()
            self.changed.hide()
            self.unplanned.hide()
            self._show_marks(None)
            self._style = "QFrame#DayCell { background: transparent; }"
            self.setStyleSheet(self._style)
            self.setToolTip("")
            return

        level = data.level(levels) if data is not None else DayLevel.EMPTY
        foreground, background = _heat_colors(heatmap_style, level)
        weekend = day.weekday() >= 5
        if muted:
            foreground, background = Palette.TEXT_FAINT, Palette.SURFACE_ALT
        elif weekend and level is DayLevel.EMPTY:
            background = Palette.SURFACE_ALT

        self._style = (
            f"QFrame#DayCell {{ background: {background};"
            f" border-radius: {Metrics.RADIUS_SM}px; }}")
        self.setStyleSheet(self._style)

        number_color = foreground
        if level is DayLevel.EMPTY and not (muted or weekend):
            number_color = Palette.TEXT
        self.number.setText(str(day.day))
        if today is not None and day == today and not muted:
            # Сегодня — заливкой числа, а не рамкой вокруг клетки: рамка спорила
            # с соседними клетками за внимание и ломала ровность сетки.
            badge_background = Palette.PRIMARY_PRESSED if dark_mode_enabled() else Palette.PRIMARY
            self.number.setStyleSheet(
                f"font-size: 11px; font-weight: 700;"
                f" color: {Palette.TEXT_ON_PRIMARY}; background: {badge_background};"
                f" border: 1px solid {Palette.SURFACE};"
                f" border-radius: {DAY_BADGE // 2}px;")
        else:
            self.number.setStyleSheet(
                f"font-size: 12px; font-weight: 600; color: {number_color};"
                " background: transparent;")

        self.alert.setVisible(bool(data is not None and data.overdue and not muted))
        self.changed.setVisible(bool(data is not None and data.amount_changed and not muted))
        self.unplanned.setVisible(bool(data is not None and data.unplanned and not muted))
        self._show_marks(None if muted else data)

        if data is None or not data.count:
            self.total.setText("")
            self.detail.setText("")
            self.setToolTip("")
            return

        self.total.setText(money(data.total, short=True))
        self.total.setStyleSheet(
            f"font-size: 12px; font-weight: 600;"
            f" color: {foreground};")
        self.detail.setStyleSheet(f"color: {foreground}; font-size: 11px;")
        names = [p.title for p in data.payments[:2]]
        if data.count > 2:
            names.append(f"ещё {data.count - 2}")
        self.detail.setText("\n".join(name[:22] for name in names))
        self.setToolTip(self._tooltip(data, level))

    def _show_marks(self, data: Day | None) -> None:
        """Точки цветов статей ДДС, которые есть среди оплат дня."""
        colors: list[QColor] = []
        if data is not None:
            for payment in data.payments:
                color = marks.color_of(payment.dds_item)
                if color is not None and color.name() not in {c.name() for c in colors}:
                    colors.append(color)
        for index, dot in enumerate(self.mark_dots):
            if index < len(colors):
                dot.setStyleSheet(DOT_STYLE.format(colors[index].name()))
                dot.show()
            else:
                dot.hide()

    def _tooltip(self, data: Day, level: DayLevel) -> str:
        lines = [
            f"{data.day:%d.%m.%Y} · {level.title}",
            f"платежей: {data.count} · сумма: {money(data.total)} ₽",
        ]
        if data.overdue:
            lines.append(f"просрочено: {data.overdue}")
        if data.amount_changed:
            lines.append(f"сумма изменена: {data.amount_changed}")
        if data.unplanned:
            lines.append(f"не было запланировано: {data.unplanned}")
        by_note: dict[str, int] = {}
        for payment in data.payments:
            if note := marks.note_of(payment.dds_item):
                by_note[note] = by_note.get(note, 0) + 1
        lines.extend(f"● {note}: {count}" for note, count in by_note.items())
        lines.append("")
        for payment in data.payments[:8]:
            line = f"{money(payment.amount)} ₽ — {payment.title} ({payment.status.title})"
            if payment.amount_changed:
                line += f" · {payment.amount_change_text}"
            lines.append(line)
        if data.count > 8:
            lines.append(f"…ещё {data.count - 8}")
        return "\n".join(lines)

    # --- взаимодействие -------------------------------------------------------

    def mousePressEvent(self, event: QMouseEvent) -> None:
        self._press = event.position().toPoint()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self.day is not None and event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.data if self.data is not None else Day(day=self.day))
        super().mouseReleaseEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        """Перетаскивание клетки переносит весь день — неоплаченное из него.

        Отдельные оплаты выбираются в списке дня: в клетку помещаются два
        названия из десяти, и указать мышью на нужную строку в ней не на что.
        """
        if not (event.buttons() & Qt.MouseButton.LeftButton) or self.data is None:
            return
        movable = [p.id for p in self.data.payments if p.status.open]
        if not movable:
            return
        start = getattr(self, "_press", event.position().toPoint())
        moved = (event.position().toPoint() - start).manhattanLength()
        if moved < QApplication.startDragDistance():
            return
        drag = QDrag(self)
        drag.setMimeData(payment_mime(movable))
        drag.setPixmap(drag_badge(len(movable), self))
        drag.exec(Qt.DropAction.MoveAction)

    def dragEnterEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        if self.day is None or not event.mimeData().hasFormat(MIME_PAYMENT):
            return
        event.acceptProposedAction()
        # Клетка под курсором подсвечивается: без неё в сетке 7×6 не понять,
        # на какое число попадёт перенос.
        self.setStyleSheet(
            f"QFrame {{ background: {Palette.SURFACE_ALT};"
            f" border: 2px dashed {Palette.PRIMARY};"
            f" border-radius: {Metrics.RADIUS_SM}px; }}")

    def dragLeaveEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        self.setStyleSheet(self._style)

    def dropEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        self.setStyleSheet(self._style)
        ids = payment_ids(event.mimeData())
        if self.day is None or not ids:
            return
        # День целиком тянут за клетку, выбранные оплаты — из списка дня.
        # Разница важна: перенос всего дня стоит подтвердить, выбранное — нет.
        self.payments_dropped.emit(ids, self.day, isinstance(event.source(), DayCell))
        event.acceptProposedAction()


class MonthGrid(QWidget):
    """Сетка 7×6 с днями месяца."""

    day_clicked = Signal(object)
    payments_moved = Signal(object, object, bool)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.levels = DEFAULT_DAY_LEVELS
        self.heatmap_style = PaymentHeatmapStyle.BLUE
        # Подложка темнее клеток: без неё белые клетки лежали на почти белом
        # фоне страницы и сливались с ним в одно поле. Края дней теперь держат
        # промежутки между плитками, а не рамка вокруг каждой.
        self.setObjectName("MonthGrid")
        self.setStyleSheet(
            f"QWidget#MonthGrid {{ background: {Palette.BORDER};"
            f" border-radius: {Metrics.RADIUS}px; }}")
        layout = QGridLayout(self)
        layout.setContentsMargins(5, 5, 5, 5)
        layout.setSpacing(4)

        for column, name in enumerate(WEEKDAYS):
            label = QLabel(name, self)
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            colour = Palette.TEXT_FAINT if column >= 5 else Palette.TEXT_MUTED
            label.setStyleSheet(f"font-size: 11px; font-weight: 600; color: {colour};")
            layout.addWidget(label, 0, column)

        self.cells: list[DayCell] = []
        for index in range(42):
            cell = DayCell(self)
            cell.clicked.connect(self.day_clicked.emit)
            cell.payments_dropped.connect(self.payments_moved.emit)
            layout.addWidget(cell, 1 + index // 7, index % 7)
            self.cells.append(cell)
        for column in range(7):
            layout.setColumnStretch(column, 1)
        for row in range(1, 7):
            layout.setRowStretch(row, 1)

    def show_month(
        self,
        year: int,
        month: int,
        days: dict[date, Day],
        *,
        levels: tuple[float, float, float] | None = None,
        heatmap_style: PaymentHeatmapStyle = PaymentHeatmapStyle.BLUE,
        today: date | None = None,
    ) -> None:
        """Раскладывает месяц. Дни соседних месяцев показываются приглушённо."""
        if levels is not None:
            self.levels = levels
        self.heatmap_style = heatmap_style
        moment = today or date.today()
        first = date(year, month, 1)
        # Сетка начинается с понедельника недели, в которую попало первое число.
        start = first - timedelta(days=first.weekday())
        for index, cell in enumerate(self.cells):
            day = start + timedelta(days=index)
            cell.show_day(
                day,
                days.get(day),
                levels=self.levels,
                heatmap_style=self.heatmap_style,
                today=moment,
                muted=day.month != month,
            )

    @staticmethod
    def month_range(year: int, month: int) -> tuple[date, date]:
        last = calendar.monthrange(year, month)[1]
        return date(year, month, 1), date(year, month, last)


class DayPaymentList(QListWidget):
    """Оплаты выбранного дня. Отсюда их переносят на другую дату.

    Выделение множественное: на один день приходится и десять оплат, а
    переносят обычно часть из них — например, всё по одному поставщику.
    Неоплаченные строки не тянутся вовсе, статус «Оплачено» датой не двигают.
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setDragEnabled(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragOnly)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)

    @staticmethod
    def mark(item: QListWidgetItem, payment: Payment) -> QListWidgetItem:
        """Привязывает оплату к строке списка."""
        item.setData(ROLE_PAYMENT_ID, payment.id)
        item.setData(ROLE_MOVABLE, payment.status.open)
        return item

    def selected_ids(self, *, movable_only: bool = True) -> list[int]:
        return [
            int(item.data(ROLE_PAYMENT_ID) or 0)
            for item in self.selectedItems()
            if item.data(ROLE_PAYMENT_ID) and (not movable_only or item.data(ROLE_MOVABLE))
        ]

    def startDrag(self, actions) -> None:  # type: ignore[no-untyped-def]
        """Тянем выделенное. Строки списка не трогаем — дату меняет страница."""
        ids = self.selected_ids()
        if not ids:
            return
        drag = QDrag(self)
        drag.setMimeData(payment_mime(ids))
        drag.setPixmap(drag_badge(len(ids), self))
        drag.exec(Qt.DropAction.MoveAction)


class LevelLegend(QWidget):
    """Образцы заливки тепловой карты и обозначения пометок."""

    def __init__(self, parent: QWidget | None = None, *, show_marks: bool = True) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        caption = QLabel("Сумма за день, ₽", self)
        caption.setObjectName("Hint")
        layout.addWidget(caption)
        self._labels: list[QLabel] = []
        for _ in range(4):
            label = QLabel("", self)
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            layout.addWidget(label)
            self._labels.append(label)
        layout.addStretch(1)
        if not show_marks:
            return
        for colour, title, hint in (
            (Palette.DANGER, "просрочка", "В дне есть просроченная оплата"),
            (Palette.WARNING, "сумма изменена",
             "Сумму оплаты поменял менеджер или администратор — "
             "прежняя видна в подсказке дня и в таблице"),
        ):
            mark = QWidget(self)
            mark.setToolTip(hint)
            mark_layout = QHBoxLayout(mark)
            mark_layout.setContentsMargins(0, 0, 0, 0)
            mark_layout.setSpacing(4)
            dot = QLabel("●", mark)
            dot.setStyleSheet(f"font-size: 10px; color: {colour};")
            mark_layout.addWidget(dot)
            label = QLabel(title, mark)
            label.setObjectName("Hint")
            mark_layout.addWidget(label)
            layout.addWidget(mark)

    def show_levels(
        self, levels: tuple[float, float, float], style: PaymentHeatmapStyle,
    ) -> None:
        low, middle, high = levels
        ranges = (
            (DayLevel.LIGHT, 0, low),
            (DayLevel.MEDIUM, low, middle),
            (DayLevel.HIGH, middle, high),
            (DayLevel.CRITICAL, high, None),
        )
        for label, (level, lower, upper) in zip(self._labels, ranges):
            foreground, background = _heat_colors(style, level)
            if upper is None:
                threshold = money(lower).removesuffix(",00")
                label.setText(f"> {threshold}")
                label.setToolTip(f"Свыше {money(lower)} ₽")
            else:
                threshold = money(upper).removesuffix(",00")
                label.setText(f"≤ {threshold}")
                lower_text = money(lower) if lower else "0"
                label.setToolTip(f"Свыше {lower_text} ₽, до {money(upper)} ₽ включительно")
            label.setStyleSheet(
                f"font-size: 11px; font-weight: 600; padding: 3px 8px;"
                f" color: {foreground}; background: {background};"
                f" border-radius: {Metrics.RADIUS_SM}px;")
