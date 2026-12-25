"""Локальная аркада для экрана техработ в оплатах."""
from __future__ import annotations

import random
from dataclasses import dataclass
from time import monotonic

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap, QPolygonF,
)
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QPushButton, QStackedWidget, QVBoxLayout, QWidget,
)

from .. import icons
from ..resources import asset
from ..theme import Metrics
from .common import Subtitle, Title


PRODUCTS = ("Духи", "Помада", "Сыворотка", "Крем", "Тушь", "Пудра")
ACCENT = "#f400a1"
INK = "#191919"
MUTED = "#666666"
PINK_MIST = "#fff9fd"
PINK_BORDER = "#e1bbd2"
ROUND_SECONDS = 45
HUD_HEIGHT = 105
SPRITE_SIZE = 68
BASKET_TOP = 39


@dataclass
class Product:
    kind: int
    x: float
    y: float = -SPRITE_SIZE


class OrderGame(QWidget):
    """Экран техработ с игрой, которая работает в процессе приложения."""

    retry_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("PaymentsGame")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setStyleSheet(f"""
            QWidget#PaymentsGame {{ background: white; }}
            QFrame#PaymentsWarning {{
                background: {PINK_MIST}; border: 1px solid {PINK_BORDER}; border-radius: 8px;
            }}
            QFrame#ArcadeInvitation {{ background: #ffffff; border: 1px solid #e6e6e6; border-radius: 8px; }}
            QLabel#ArcadeTitle {{ color: {INK}; font-size: 32px; font-weight: 600; }}
            QLabel#PageTitle {{ color: {INK}; }}
            QLabel#PageSubtitle {{ color: {MUTED}; font-size: 14px; }}
            QPushButton {{ color: {INK}; background: #ffffff; border: 1px solid #d5d5d5;
                border-radius: 6px; padding: 8px 14px; }}
            QPushButton:hover, QPushButton:focus {{ color: #a00068; border-color: {ACCENT}; }}
            QPushButton:disabled {{ color: #777777; background: #f5f5f5; border-color: #e6e6e6; }}
            QPushButton#ArcadePlay {{
                background: {ACCENT}; border: 1px solid {ACCENT}; color: #13000d;
                min-width: 100px; padding: 9px 18px; font-weight: 600;
            }}
            QPushButton#ArcadePlay:hover {{ background: #f86ac7; }}
            QPushButton#ArcadePlay:focus {{ border: 1px solid {INK}; }}
        """)
        root = QVBoxLayout(self)
        root.setContentsMargins(Metrics.PAD + 8, Metrics.PAD + 4, Metrics.PAD + 8, Metrics.PAD)
        root.setSpacing(12)

        warning = QFrame(self)
        warning.setObjectName("PaymentsWarning")
        warning_layout = QHBoxLayout(warning)
        warning_layout.setContentsMargins(18, 16, 18, 16)
        marker = QLabel(warning)
        marker.setPixmap(icons.icon("warning", "#b90078").pixmap(24, 24))
        warning_layout.addWidget(marker, 0, Qt.AlignmentFlag.AlignTop)

        copy = QVBoxLayout()
        copy.setSpacing(4)
        self.title = Title("", warning)
        self.message = Subtitle("", warning)
        copy.addWidget(self.title)
        copy.addWidget(self.message)
        warning_layout.addLayout(copy, 1)
        root.addWidget(warning)
        self.set_unreachable(False)

        self._screens = QStackedWidget(self)
        root.addWidget(self._screens, 1)
        self._invitation = QWidget(self._screens)
        self._arcade = QWidget(self._screens)
        self.board = OrderBoard(self._arcade)
        invitation = QVBoxLayout(self._invitation)
        invitation.setContentsMargins(0, 0, 0, 0)
        hero = QFrame(self._invitation)
        hero.setObjectName("ArcadeInvitation")
        hero_layout = QHBoxLayout(hero)
        hero_layout.setContentsMargins(22, 18, 18, 18)
        hero_layout.setSpacing(18)
        invitation_copy = QVBoxLayout()
        invitation_copy.setSpacing(10)
        title = Title("Собери заказ", hero)
        title.setObjectName("ArcadeTitle")
        invitation_copy.addWidget(title)
        invitation_copy.addWidget(Subtitle(
            "Ловите товары из списка заказа мышью или стрелками. На раунд даётся 45 секунд."))
        self.play = QPushButton("Играть", hero)
        self.play.setObjectName("ArcadePlay")
        self.play.clicked.connect(self._play)
        invitation_copy.addWidget(self.play, 0, Qt.AlignmentFlag.AlignLeft)
        hero_layout.addLayout(invitation_copy, 1)
        preview = self.board.preview()
        if not preview.isNull():
            products = QLabel(hero)
            products.setPixmap(preview)
            hero_layout.addWidget(products, 0, Qt.AlignmentFlag.AlignVCenter)
        invitation.addWidget(hero)
        invitation.addStretch()
        self._screens.addWidget(self._invitation)

        arcade = QVBoxLayout(self._arcade)
        arcade.setContentsMargins(0, 0, 0, 0)
        arcade.addWidget(self.board, 1)
        controls = QHBoxLayout()
        self.start = QPushButton("Начать заново", self._arcade)
        self.start.clicked.connect(self.board.start)
        self.board.round_started.connect(self._started)
        self.board.round_finished.connect(self._finished)
        controls.addWidget(self.start)
        back = QPushButton("Закрыть игру", self._arcade)
        back.clicked.connect(self.reset)
        controls.addWidget(back)
        controls.addStretch()
        arcade.addLayout(controls)
        self._screens.addWidget(self._arcade)

        footer = QHBoxLayout()
        footer.addStretch(1)
        self.retry = QPushButton("Проверить доступность оплат", self)
        self.retry.clicked.connect(self.retry_requested)
        footer.addWidget(self.retry)
        root.addLayout(footer)

    def set_unreachable(self, value: bool) -> None:
        self.title.setText("Сервер оплат недоступен" if value else "В «Оплатах» идут техработы")
        self.message.setText(
            "Приложение восстановит раздел автоматически, когда вернётся связь." if value else
            "Обновляем сервер. Раздел временно недоступен и откроется автоматически, "
            "когда работы закончатся.")

    def _play(self) -> None:
        self._screens.setCurrentWidget(self._arcade)
        self.board.start()

    def reset(self) -> None:
        self._screens.setCurrentWidget(self._invitation)
        self.board.stop()

    def _started(self) -> None:
        self.start.setText("Начать заново")

    def _finished(self) -> None:
        self.start.setText("Играть ещё")


class OrderBoard(QWidget):
    round_started = Signal()
    round_finished = Signal()

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setMinimumSize(500, 310)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)
        self.setAccessibleName("Игра «Собери заказ»")
        self.setAccessibleDescription(
            "Двигайте корзину мышью или стрелками и ловите товары из списка заказа.")
        self._timer = QTimer(self, interval=16)
        self._timer.timeout.connect(self._tick)
        self._running = False
        self._finished = False
        self._best = 0
        self._basket = 0.5
        self._remaining = float(ROUND_SECONDS)
        self._score = 0
        self._combo = 0
        self._orders = 0
        self._order: list[int] = []
        self._falling: list[Product] = []
        self._spawn_in = 0.0
        self._last_frame = 0.0
        self._feedback = ""
        self._feedback_until = 0.0
        atlas = QPixmap(str(asset("payments-products.png")))
        cell_width, cell_height = atlas.width() // 3, atlas.height() // 2
        self._sprites = tuple(
            atlas.copy(i % 3 * cell_width, i // 3 * cell_height, cell_width, cell_height)
            for i in range(len(PRODUCTS))) if not atlas.isNull() else ()

    def stop(self) -> None:
        self._timer.stop()
        self._running = False

    def preview(self) -> QPixmap:
        if not self._sprites:
            return QPixmap()
        preview = QPixmap(192, 142)
        preview.fill(Qt.GlobalColor.transparent)
        painter = QPainter(preview)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#ffedf7"))
        painter.drawRoundedRect(QRectF(preview.rect()), 8, 8)
        self._product(painter, QRectF(7, 45, 93, 93), 5)
        self._product(painter, QRectF(82, 36, 105, 105), 1)
        self._product(painter, QRectF(37, 1, 119, 119), 0)
        painter.end()
        return preview

    def start(self) -> None:
        self._remaining = float(ROUND_SECONDS)
        self._score = self._combo = self._orders = 0
        self._basket = 0.5
        self._falling.clear()
        self._feedback = ""
        self._new_order()
        self._spawn_in = 0.0
        self._running, self._finished = True, False
        self.setFocus()
        self._resume()
        self.round_started.emit()

    def _new_order(self) -> None:
        self._order = random.sample(range(len(PRODUCTS)), min(3 + self._orders // 2, 5))

    def _resume(self) -> None:
        self._last_frame = monotonic()
        if self._running and self.isVisible():
            self._timer.start()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._resume()

    def hideEvent(self, event) -> None:
        self._timer.stop()
        super().hideEvent(event)

    def _move(self, x: float) -> None:
        edge = 48 / self.width()
        self._basket = min(1 - edge, max(edge, x))
        self.update()

    def mouseMoveEvent(self, event) -> None:
        self._move(event.position().x() / self.width())

    def mousePressEvent(self, event) -> None:
        self.setFocus()
        self._move(event.position().x() / self.width())

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Left:
            self._move(self._basket - 34 / self.width())
        elif event.key() == Qt.Key.Key_Right:
            self._move(self._basket + 34 / self.width())
        else:
            super().keyPressEvent(event)

    def _tick(self) -> None:
        now = monotonic()
        elapsed = min(now - self._last_frame, 0.08)
        self._last_frame = now
        self._remaining -= elapsed
        self._spawn_in -= elapsed
        if self._spawn_in <= 0:
            kind = (random.choice(self._order) if random.random() < 0.7
                    else random.randrange(len(PRODUCTS)))
            self._falling.append(Product(kind, random.uniform(0.10, 0.90)))
            self._spawn_in = max(0.38, 0.90 - self._orders * 0.07)

        floor = self.height() - BASKET_TOP - HUD_HEIGHT - SPRITE_SIZE
        speed = (floor + SPRITE_SIZE) / max(0.9, 2.45 - 0.19 * self._orders)
        for item in self._falling:
            item.y += speed * elapsed
            if item.y < floor:
                continue
            if abs(item.x - self._basket) * self.width() <= 56:
                self._catch(item.kind)
            elif item.kind in self._order:
                self._combo = 0
        self._falling = [item for item in self._falling if item.y < floor]

        if self._remaining <= 0:
            self._remaining = 0
            self._running, self._finished = False, True
            self._best = max(self._best, self._score)
            self._timer.stop()
            self.round_finished.emit()
        self.update()

    def _catch(self, kind: int) -> None:
        self._feedback_until = monotonic() + 0.85
        if kind not in self._order:
            self._combo = 0
            self._remaining -= 2
            self._feedback = "Лишний товар  −2 с"
            return
        self._order.remove(kind)
        self._combo += 1
        points = 10 + 2 * min(self._combo - 1, 10)
        self._score += points
        self._feedback = f"+{points}"
        if not self._order:
            self._orders += 1
            self._score += 25
            self._feedback = f"Заказ собран  +{points + 25}"
            self._new_order()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        outline = QPainterPath()
        outline.addRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 8, 8)
        painter.setClipPath(outline)
        painter.setPen(Qt.PenStyle.NoPen)
        width, height = self.width(), self.height()
        gradient = QLinearGradient(0, HUD_HEIGHT, 0, height)
        gradient.setColorAt(0, QColor("#ffffff"))
        gradient.setColorAt(1, QColor(PINK_MIST))
        painter.fillPath(outline, gradient)
        center = Qt.AlignmentFlag.AlignCenter

        if not self._running:
            heading = "Время вышло" if self._finished else "Собери заказ"
            subtitle = (f"Заказов: {self._orders}   •   Очки: {self._score}   •   Рекорд: {self._best}"
                        if self._finished else "Ловите товары из списка и собирайте серии.")
            self._text(painter, QRectF(0, height / 2 - 62, width, 54),
                       heading, INK, 28, center)
            self._text(painter, QRectF(0, height / 2, width, 28),
                       subtitle, INK, 13, center)
            self._text(painter, QRectF(0, height / 2 + 38, width, 26),
                       "Мышь или ← →   •   Лишний товар отнимает 2 секунды",
                       MUTED, 11, center)
            painter.setClipping(False)
            painter.setPen(QPen(QColor(PINK_BORDER)))
            painter.drawPath(outline)
            return

        for item in self._falling:
            box = QRectF(item.x * width - SPRITE_SIZE / 2, HUD_HEIGHT + item.y,
                         SPRITE_SIZE, SPRITE_SIZE)
            self._product(painter, box, item.kind)
        painter.fillRect(0, 0, width, HUD_HEIGHT, QColor("#ffffff"))
        painter.fillRect(0, HUD_HEIGHT - 1, width, 1, QColor(PINK_BORDER))
        hud = (f"Время {int(self._remaining + .999):02d} с      Очки {self._score}"
               f"      Заказы {self._orders}      Серия {self._combo}")
        self._text(painter, QRectF(16, 5, width - 32, 29), hud, INK, 12, center)
        start = (width - len(self._order) * 78) / 2
        for index, kind in enumerate(self._order):
            card = QRectF(start + index * 78 + 3, 34, 72, 63)
            painter.setBrush(QColor(PINK_MIST))
            painter.setPen(QPen(QColor("#eedde8")))
            painter.drawRoundedRect(card, 8, 8)
            self._product(painter, QRectF(card.center().x() - 23, 36, 46, 46), kind)
            self._text(painter, QRectF(card.left(), 79, card.width(), 16),
                       PRODUCTS[kind], INK, 8, center)

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(ACCENT))
        basket_x, basket_y = self._basket * width, height - BASKET_TOP
        painter.drawPolygon(QPolygonF([
            QPointF(basket_x - 44, basket_y + 3), QPointF(basket_x + 44, basket_y + 3),
            QPointF(basket_x + 32, basket_y + 28), QPointF(basket_x - 32, basket_y + 28),
        ]))
        painter.setBrush(QColor(INK))
        painter.drawRoundedRect(QRectF(basket_x - 47, basket_y - 3, 94, 8), 4, 4)
        painter.setBrush(QColor("#650044"))
        for offset in (-15, 0, 15):
            painter.drawRoundedRect(QRectF(basket_x + offset - 2, basket_y + 9, 4, 13), 2, 2)
        if self._feedback and monotonic() < self._feedback_until:
            self._text(painter, QRectF(0, height - 66, width, 25),
                       self._feedback, "#a00068", 12, center)
        painter.fillRect(0, height - 4, round(width * self._remaining / ROUND_SECONDS),
                         4, QColor(ACCENT))
        painter.setClipping(False)
        painter.setPen(QPen(QColor(PINK_BORDER)))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(outline)

    def _product(self, painter: QPainter, box: QRectF, kind: int) -> None:
        if self._sprites:
            sprite = self._sprites[kind]
            painter.drawPixmap(box, sprite, QRectF(sprite.rect()))
        else:
            self._text(painter, box, PRODUCTS[kind], "#a00068", 10, Qt.AlignmentFlag.AlignCenter)

    @staticmethod
    def _text(painter: QPainter, box: QRectF, text: str, color: str, size: int,
              alignment: Qt.AlignmentFlag) -> None:
        font = painter.font()
        font.setPointSize(size)
        font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(font)
        painter.setPen(QColor(color))
        painter.drawText(box, alignment, text)
