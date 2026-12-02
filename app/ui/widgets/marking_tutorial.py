"""Встроенный проигрыватель учебного ролика по маркировке."""
from pathlib import Path

from PySide6.QtCore import QSignalBlocker, Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QPushButton, QSlider, QStackedWidget,
    QVBoxLayout, QWidget,
)


class MarkingTutorial(QDialog):
    def __init__(self, path: Path, parent: QWidget) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle("Маркировка наборов и адвент-календарей")
        self.resize(920, 590)

        self._url = QUrl.fromLocalFile(str(path))
        self._player = QMediaPlayer(self)
        self._player.setAudioOutput(QAudioOutput(self))

        self._screen = QStackedWidget(self)
        self._intro = QLabel(
            "Наборы и адвент-календари\n\n"
            "От заказа кода на коробку до проверки документа в «Честном знаке».", self)
        self._intro.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._intro.setWordWrap(True)
        self._video = QVideoWidget(self)
        self._screen.addWidget(self._intro)
        self._screen.addWidget(self._video)
        self._player.setVideoOutput(self._video)

        self._play_button = QPushButton("Смотреть", self)
        self._play_button.clicked.connect(self._toggle_playback)
        self._seek = QSlider(Qt.Orientation.Horizontal, self)
        self._seek.setAccessibleName("Позиция видео")
        self._seek.setRange(0, 0)
        self._seek.setEnabled(False)
        self._seek.valueChanged.connect(self._player.setPosition)
        self._time = QLabel("0:00 / 0:00", self)
        self._external_button = QPushButton("Открыть в видеоплеере", self)
        self._external_button.clicked.connect(self._open_externally)
        self._external_button.hide()
        close_button = QPushButton("Закрыть", self)
        close_button.clicked.connect(self.reject)

        controls = QHBoxLayout()
        controls.addWidget(self._play_button)
        controls.addWidget(self._seek, 1)
        controls.addWidget(self._time)
        controls.addWidget(self._external_button, 1)
        controls.addWidget(close_button)
        layout = QVBoxLayout(self)
        layout.addWidget(self._screen, 1)
        layout.addLayout(controls)
        self._play_button.setFocus()

        self._player.playbackStateChanged.connect(self._playback_changed)
        self._player.durationChanged.connect(self._duration_changed)
        self._player.positionChanged.connect(self._position_changed)
        self._player.seekableChanged.connect(self._seek.setEnabled)
        self._player.mediaStatusChanged.connect(self._media_status_changed)
        self._player.errorOccurred.connect(self._show_error)
        self._player.setSource(self._url)

    def done(self, result: int) -> None:
        self._player.stop()
        super().done(result)

    def _toggle_playback(self) -> None:
        if self._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self._player.pause()
        else:
            self._player.play()

    def _media_status_changed(self, status: QMediaPlayer.MediaStatus) -> None:
        if status == QMediaPlayer.MediaStatus.EndOfMedia:
            self._play_button.setText("Смотреть снова")

    def _playback_changed(self, state: QMediaPlayer.PlaybackState) -> None:
        if state == QMediaPlayer.PlaybackState.PlayingState:
            self._screen.setCurrentWidget(self._video)
            self._play_button.setText("Пауза")
        else:
            self._play_button.setText("Смотреть" if self._screen.currentWidget() is self._intro
                                      else "Продолжить")

    def _duration_changed(self, duration: int) -> None:
        self._seek.setMaximum(duration)
        self._position_changed(self._player.position())

    def _position_changed(self, position: int) -> None:
        if not self._seek.isSliderDown():
            with QSignalBlocker(self._seek):
                self._seek.setValue(position)
        self._time.setText(f"{_minutes(position)} / {_minutes(self._player.duration())}")

    def _show_error(self, *_args: object) -> None:
        self._intro.setText("Встроенный проигрыватель не смог открыть ролик.")
        self._screen.setCurrentWidget(self._intro)
        self._play_button.hide()
        self._seek.hide()
        self._time.hide()
        self._external_button.show()

    def _open_externally(self) -> None:
        if not QDesktopServices.openUrl(self._url):
            self._intro.setText("Не удалось открыть ролик в системном видеоплеере.")


def _minutes(milliseconds: int) -> str:
    minutes, seconds = divmod(milliseconds // 1000, 60)
    return f"{minutes}:{seconds:02d}"
