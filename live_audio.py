"""Regras de áudio do Ao vivo: estado do mixer, transporte e arquivos de pad."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QElapsedTimer, QObject, QTimer, QUrl, QVariantAnimation, Signal
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer

try:
    from . import loops
    from .common import application_asset, key_pitch
except ImportError:
    import loops
    from common import application_asset, key_pitch

CHANNELS = (
    ("click", "Click"),
    ("shimmer", "Pad 1 — Shimmer"),
    ("guitar", "Pad 2 — Guitar"),
    ("custom", "Pad 3 — Custom"),
    ("loop", "Loop"),
    ("fx", "FX"),
)
PAD_CHANNELS = ("shimmer", "guitar", "custom")
RAMP_CHANNELS = (*PAD_CHANNELS, "loop", "fx")  # o click continua como guia
PAD_FADE_MS = 3000
RAMP_MS = 4000
DEFAULT_VOLUMES = {"click": 80, "shimmer": 70, "guitar": 65, "custom": 60, "loop": 75, "fx": 60}
DEFAULT_MUTED = ("click", "loop", "fx")
PAD_NAMES = ("c", "csus", "d", "dsus", "e", "f", "fsus", "g", "gsus", "a", "asus", "b")


class MixerState:
    """Volume, mute e solo de cada canal. Canal oculto não participa do solo."""

    def __init__(self) -> None:
        self.volume = dict(DEFAULT_VOLUMES)
        self.muted = set(DEFAULT_MUTED)
        self.solo: set[str] = set()
        self.visible = {channel for channel, _ in CHANNELS}
        self.ramp = 1.0  # 1 = volume normal, 0 = rampa concluída

    def set_visible(self, channel: str, visible: bool) -> None:
        (self.visible.add if visible else self.visible.discard)(channel)

    def gain(self, channel: str) -> float:
        soloed = self.solo & self.visible
        if channel not in self.visible or channel in self.muted or (soloed and channel not in soloed):
            return 0.0
        ramp = self.ramp if channel in RAMP_CHANNELS else 1.0
        return self.volume[channel] / 100 * ramp


def pad_file(layer: str, musical_key: str) -> Path | None:
    """Mesma organização de pastas do app Android, com assets/Pads como reserva."""
    pitch = key_pitch(musical_key)
    if pitch is None:
        return None
    name = PAD_NAMES[pitch]
    relative = {
        "shimmer": f"shimmer_pads/shimmer_{name}.mp3",
        "guitar": f"guitar_pads/guitar_{name}.mp3",
        "custom": f"pads_cont/{name}.m4a",
    }[layer]
    roots = [application_asset("sounds")]
    loops_root = loops.loops_dir()
    if loops_root:
        roots.append(loops_root.parent)
    candidates = [root / relative for root in roots]
    if layer == "custom":
        candidates.append(application_asset(f"Pads/{name}.m4a"))
    return next((path for path in candidates if path.is_file()), None)


class LoopingPlayer(QObject):
    """Player de repetição contínua usado pelos pads e pelo loop."""

    def __init__(self, parent: QObject) -> None:
        super().__init__(parent)
        self.player = QMediaPlayer(self)
        self.output = QAudioOutput(self)
        self.player.setAudioOutput(self.output)
        self.player.setLoops(QMediaPlayer.Loops.Infinite)
        self.path: Path | None = None
        self.level = 0.0
        self.envelope = 1.0
        self.fade: QVariantAnimation | None = None

    def set_level(self, level: float) -> None:
        self.level = level
        self.output.setVolume(level * self.envelope)

    def fade_out(self, duration_ms: int, done) -> None:
        self.fade = QVariantAnimation(self)
        self.fade.setStartValue(float(self.envelope))
        self.fade.setEndValue(0.0)
        self.fade.setDuration(duration_ms)
        self.fade.valueChanged.connect(self._set_envelope)
        self.fade.finished.connect(done)
        self.fade.start()

    def _set_envelope(self, value: float) -> None:
        self.envelope = value
        self.output.setVolume(self.level * value)

    def load(self, path: Path | None) -> None:
        if path == self.path:
            return
        self.path = path
        self.player.stop()
        self.player.setSource(QUrl.fromLocalFile(str(path)) if path else QUrl())

    def play(self) -> None:
        if self.path and self.player.playbackState() != QMediaPlayer.PlaybackState.PlayingState:
            self.player.play()


class Transport(QObject):
    """Linha do tempo da música. Sem MP3, um relógio interno substitui o player."""

    position_changed = Signal(int)
    playing_changed = Signal(bool)
    duration_found = Signal(int)

    def __init__(self, parent: QObject) -> None:
        super().__init__(parent)
        self.player = QMediaPlayer(self)
        self.output = QAudioOutput(self)
        self.player.setAudioOutput(self.output)
        self.has_audio = False
        self.fallback_ms = 0
        self._offset = 0
        self._virtual_playing = False
        self._clock = QElapsedTimer()
        self.timer = QTimer(self)
        self.timer.setInterval(50)
        self.timer.timeout.connect(self._tick)
        self.player.playbackStateChanged.connect(self._media_state)
        self.player.durationChanged.connect(lambda ms: ms > 0 and self.has_audio and self.duration_found.emit(ms))

    def load(self, path: Path | None, fallback_ms: int) -> None:
        self.stop()
        self.has_audio = path is not None
        self.fallback_ms = fallback_ms
        self.player.setSource(QUrl.fromLocalFile(str(path)) if path else QUrl())

    def is_playing(self) -> bool:
        if self.has_audio:
            return self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
        return self._virtual_playing

    def duration(self) -> int:
        return max(self.player.duration(), self.fallback_ms) if self.has_audio else self.fallback_ms

    def position(self) -> int:
        if self.has_audio:
            return self.player.position()
        elapsed = self._clock.elapsed() if self._virtual_playing else 0
        return min(self._offset + elapsed, self.fallback_ms)

    def play(self) -> None:
        if self.has_audio:
            self.player.play()
        elif not self._virtual_playing and self.fallback_ms:
            self._virtual_playing = True
            self._clock.start()
            self.timer.start()
            self.playing_changed.emit(True)

    def pause(self) -> None:
        if self.has_audio:
            self.player.pause()
        elif self._virtual_playing:
            self._offset = self.position()
            self._virtual_playing = False
            self.timer.stop()
            self.playing_changed.emit(False)

    def stop(self) -> None:
        if self.has_audio:
            self.player.stop()
        else:
            self.pause()
            self._offset = 0
        self.position_changed.emit(0)

    def seek(self, position_ms: int) -> None:
        position_ms = max(0, min(int(position_ms), self.duration() or int(position_ms)))
        if self.has_audio:
            self.player.setPosition(position_ms)
        else:
            self._offset = position_ms
            if self._virtual_playing:
                self._clock.restart()
        self.position_changed.emit(position_ms)

    def _media_state(self, _state: QMediaPlayer.PlaybackState) -> None:
        if not self.has_audio:
            return
        playing = self.is_playing()
        (self.timer.start if playing else self.timer.stop)()
        self.playing_changed.emit(playing)

    def _tick(self) -> None:
        position = self.position()
        self.position_changed.emit(position)
        if not self.has_audio and position >= self.fallback_ms:
            self.stop()
