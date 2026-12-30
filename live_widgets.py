"""Componentes visuais da tela Ao vivo."""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QCheckBox, QFrame, QHBoxLayout, QLabel, QPushButton, QSlider, QVBoxLayout, QWidget

try:
    from .common import format_time, section_color
except ImportError:
    from common import format_time, section_color

ACCENT = "#19c3a6"

LIVE_STYLE = f"""
QWidget#livePage {{ background: #121519; }}
QWidget#livePage QLabel {{ background: transparent; color: #f4f4f5; }}
QFrame#panel {{ background: #1a1e24; border: 1px solid #2c323a; border-radius: 12px; }}
QFrame#strip {{ background: #222730; border: 1px solid #333a45; border-radius: 10px; }}
QFrame#strip QWidget {{ background: transparent; }}
QWidget#livePage QScrollArea, QWidget#sectionList, QWidget#songRow {{ background: transparent; border: 0; }}
QLabel#heading {{ font-size: 13px; font-weight: 800; }}
QWidget#livePage QLabel#muted {{ color: #98a2b0; }}
QWidget#livePage QComboBox {{ background: #222730; color: #f4f4f5; border: 1px solid #3a424e;
  border-radius: 8px; padding: 6px 12px; }}
QWidget#livePage QComboBox QAbstractItemView {{ background: #222730; color: #f4f4f5; }}
QWidget#livePage QPushButton#key, QWidget#livePage QPushButton#mute, QWidget#livePage QPushButton#solo {{ background: #2a303a; border: 1px solid #414a57; border-radius: 6px;
  color: #f4f4f5; padding: 5px 8px; font-weight: 700; }}
QWidget#livePage QPushButton#key:checked {{ background: {ACCENT}; color: #06201b; border-color: {ACCENT}; }}
QWidget#livePage QPushButton#mute:checked {{ background: #ef4444; color: white; border-color: #ef4444; }}
QWidget#livePage QPushButton#solo:checked {{ background: #facc15; color: #211a02; border-color: #facc15; }}
QWidget#livePage QPushButton#transport {{ background: #2a303a; border: 1px solid #414a57; border-radius: 19px;
  color: #f4f4f5;
  min-width: 38px; max-width: 38px; min-height: 38px; max-height: 38px; padding: 0; font-size: 14px; }}
QWidget#livePage QPushButton#transport:checked {{ background: {ACCENT}; color: #06201b; }}
QSlider#fader {{ background: transparent; }}
QSlider#fader::groove:vertical {{ width: 8px; background: #0f1216; border: 1px solid #404856; border-radius: 4px; }}
QSlider#fader::add-page:vertical {{ background: #3b82f6; border-radius: 4px; }}
QSlider#fader::sub-page:vertical {{ background: #0f1216; border-radius: 4px; }}
QSlider#fader::handle:vertical {{ height: 14px; margin: 0 -12px; background: #cbd2dc;
  border: 1px solid #6b7482; border-radius: 4px; }}
"""


def label(text: str = "", name: str = "") -> QLabel:
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setObjectName(name)
    return widget


def button(text: str, name: str = "key", tooltip: str = "", checkable: bool = False) -> QPushButton:
    widget = QPushButton(text)
    widget.setObjectName(name)
    widget.setToolTip(tooltip)
    widget.setCheckable(checkable)
    widget.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # preserva os atalhos de teclado
    return widget


class ToggleSwitch(QCheckBox):
    def __init__(self, text: str) -> None:
        super().__init__(text)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def sizeHint(self) -> QSize:
        return QSize(46 + self.fontMetrics().horizontalAdvance(self.text()) + 8, 26)

    def hitButton(self, position) -> bool:
        return self.rect().contains(position)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        top = (self.height() - 20) // 2
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(ACCENT if self.isChecked() else "#454d59"))
        painter.drawRoundedRect(0, top, 38, 20, 10, 10)
        painter.setBrush(QColor("#ffffff"))
        painter.drawEllipse(20 if self.isChecked() else 2, top + 2, 16, 16)
        painter.setPen(QColor("#f4f4f5"))
        painter.drawText(self.rect().adjusted(46, 0, 0, 0), Qt.AlignmentFlag.AlignVCenter, self.text())


class ChannelStrip(QFrame):
    volume_changed = Signal(str, int)
    mute_changed = Signal(str, bool)
    solo_changed = Signal(str, bool)

    def __init__(self, channel: str, title: str) -> None:
        super().__init__()
        self.channel = channel
        self.setObjectName("strip")
        self.setMinimumWidth(92)
        name = label(title, "heading")
        name.setAlignment(Qt.AlignmentFlag.AlignCenter)
        name.setWordWrap(True)
        self.status = label("", "muted")
        self.status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.fader = QSlider(Qt.Orientation.Vertical)
        self.fader.setObjectName("fader")
        self.fader.setRange(0, 100)
        self.fader.setMinimumHeight(40)
        self.fader.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.fader.setAccessibleName(f"Volume de {title}")
        self.mute = button("M", "mute", f"Silenciar {title}", True)
        self.solo = button("S", "solo", f"Solo de {title}", True)
        buttons = QHBoxLayout()
        buttons.setSpacing(4)
        buttons.addWidget(self.mute)
        buttons.addWidget(self.solo)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 8, 6, 8)
        layout.addWidget(name)
        layout.addWidget(self.fader, 1, Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(self.status)
        layout.addLayout(buttons)
        self.fader.valueChanged.connect(self._on_volume)
        self.mute.toggled.connect(lambda on: self.mute_changed.emit(channel, on))
        self.solo.toggled.connect(lambda on: self.solo_changed.emit(channel, on))

    def _on_volume(self, value: int) -> None:
        self.show_level(1.0)
        self.volume_changed.emit(self.channel, value)

    def show_level(self, ramp: float) -> None:
        """Mostra o volume efetivo durante a rampa sem mexer no ajuste do fader."""
        if self.fader.isEnabled():
            self.status.setText(f"{round(self.fader.value() * ramp)}%")

    def set_missing(self, missing: bool, reason: str = "") -> None:
        self.fader.setEnabled(not missing)
        self.status.setText("Sem arquivo" if missing else f"{self.fader.value()}%")
        self.setToolTip(reason if missing else "")


class Timeline(QWidget):
    """Trilha com uma bolinha por seção e o cursor de progresso."""

    seek_requested = Signal(int)

    def __init__(self) -> None:
        super().__init__()
        self.duration_ms = 0
        self.position_ms = 0
        self.sections: list[tuple[str, int]] = []
        self.setFixedHeight(46)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_track(self, duration_ms: int, sections: list[tuple[str, int]]) -> None:
        self.duration_ms, self.sections = duration_ms, sections
        self.update()

    def set_position(self, position_ms: int) -> None:
        self.position_ms = position_ms
        self.update()

    def _x(self, position_ms: int) -> float:
        ratio = min(1.0, position_ms / self.duration_ms) if self.duration_ms else 0.0
        return 10 + ratio * (self.width() - 20)

    def mousePressEvent(self, event) -> None:
        if not self.duration_ms:
            return
        x = event.position().x()
        for _, start in self.sections:
            if abs(self._x(start) - x) <= 9:
                self.seek_requested.emit(start)
                return
        ratio = max(0.0, min(1.0, (x - 10) / max(1, self.width() - 20)))
        self.seek_requested.emit(int(ratio * self.duration_ms))

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        y = 14.0
        cursor = self._x(self.position_ms)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#3a424e"))
        painter.drawRoundedRect(QRectF(10, y - 3, self.width() - 20, 6), 3, 3)
        painter.setBrush(QColor("#3b82f6"))
        painter.drawRoundedRect(QRectF(10, y - 3, cursor - 10, 6), 3, 3)
        for name, start in self.sections:
            painter.setBrush(QColor(section_color(name)))
            painter.drawEllipse(QPointF(self._x(start), y), 6, 6)
        painter.setPen(QPen(QColor("#ffffff"), 3))
        painter.setBrush(QColor(ACCENT))
        painter.drawEllipse(QPointF(cursor, y), 8, 8)
        painter.setPen(QColor("#98a2b0"))
        area = QRectF(4, 28, self.width() - 8, 18)
        painter.drawText(area, Qt.AlignmentFlag.AlignLeft, "0:00")
        painter.drawText(area, Qt.AlignmentFlag.AlignRight, format_time(self.duration_ms))
        painter.setPen(QColor(ACCENT))
        x = max(40.0, min(self.width() - 80.0, cursor - 20))
        if 42 < cursor - 20 < self.width() - 82:  # não sobrepõe início e fim
            painter.drawText(QRectF(x, 28, 40, 18), Qt.AlignmentFlag.AlignCenter, format_time(self.position_ms))


class SongTile(QWidget):
    clicked = Signal(int)
    double_clicked = Signal(int)

    def __init__(self, index: int, title: str, details: str, meta: str, image: QPixmap | None) -> None:
        super().__init__()
        self.index, self.title, self.details, self.meta, self.image = index, title, details, meta, image
        self.active = self.playing = False
        self.setFixedSize(232, 128)
        self.setToolTip(title)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_state(self, active: bool, playing: bool) -> None:
        if (active, playing) != (self.active, self.playing):
            self.active, self.playing = active, playing
            self.update()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.index)

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.double_clicked.emit(self.index)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        area = QRectF(self.rect()).adjusted(2, 2, -2, -2)
        clip = QPainterPath()
        clip.addRoundedRect(area, 10, 10)
        painter.setClipPath(clip)
        painter.fillRect(area, QColor("#2a303a"))
        font = QFont(painter.font())
        if self.image:
            painter.drawPixmap(
                (self.width() - self.image.width()) // 2, (self.height() - self.image.height()) // 2, self.image
            )
        else:
            font.setPixelSize(40)
            painter.setFont(font)
            painter.setPen(QColor("#77818f"))
            painter.drawText(area.adjusted(0, 0, 0, -36), Qt.AlignmentFlag.AlignCenter, "♫")
        shade = QLinearGradient(0, self.height() - 100, 0, self.height())
        shade.setColorAt(0, QColor(0, 0, 0, 0))
        shade.setColorAt(1, QColor(0, 0, 0, 235))
        painter.fillRect(area, shade)
        for text, y, size, bold, color in (
            (self.title, self.height() - 58, 14, True, "#ffffff"),
            (self.details, self.height() - 38, 11, False, "#c9d0d9"),
            (self.meta + ("  ▶ Reproduzindo" if self.playing else ""), self.height() - 22, 11, self.playing,
             ACCENT if self.playing else "#c9d0d9"),
        ):
            font.setPixelSize(size)
            font.setBold(bold)
            painter.setFont(font)
            painter.setPen(QColor(color))
            fitted = painter.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, self.width() - 20)
            painter.drawText(QRectF(11, y, self.width() - 20, 18), Qt.AlignmentFlag.AlignVCenter, fitted)
        painter.setClipping(False)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(ACCENT if self.active else "#333a45"), 3 if self.active else 1))
        painter.drawRoundedRect(area, 10, 10)


class CountdownOverlay(QWidget):
    """Contagem visual 1-2-3-4 antes do início da música."""

    finished = Signal()

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.counter = 1
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.advance)
        self.label = QLabel("1", self)
        self.label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.label.setStyleSheet(
            "QLabel { color: white; font-size: 180px; font-weight: 800; "
            "background-color: rgba(15, 23, 42, 225); border-radius: 24px; }"
        )
        self.setStyleSheet("background-color: rgba(2, 6, 23, 185);")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.hide()

    def start(self, interval_ms: int) -> None:
        self.counter = 1
        self.label.setText("1")
        self.show()
        self.raise_()
        self.center()
        self.timer.start(interval_ms)

    def cancel(self) -> None:
        self.timer.stop()
        self.hide()

    def advance(self) -> None:
        if self.counter >= 4:
            self.cancel()
            self.finished.emit()
            return
        self.counter += 1
        self.label.setText(str(self.counter))

    def center(self) -> None:
        width, height = min(320, self.width()), min(240, self.height())
        self.label.setGeometry((self.width() - width) // 2, (self.height() - height) // 2, width, height)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.center()
