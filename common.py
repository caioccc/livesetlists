"""Funções compartilhadas entre o app e a tela Ao vivo."""
from __future__ import annotations

import re
import socket
import sys
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPixmap


def application_asset(name: str) -> Path:
    bundle_root = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1]))
    return bundle_root / "assets" / name

SECTION_COLORS = {
    "intro": "#2563eb",
    "verso": "#16a34a",
    "pré-refrão": "#ca8a04",
    "pre-refrão": "#ca8a04",
    "pre refrao": "#ca8a04",
    "refrão": "#dc2626",
    "refrao": "#dc2626",
    "ponte": "#9333ea",
    "final": "#475569",
    "interlúdio": "#0891b2",
    "interludio": "#0891b2",
}


def section_color(name: str) -> str:
    normalized = name.strip().casefold()
    for key, color in SECTION_COLORS.items():
        if key in normalized:
            return color
    return "#64748b"


def format_time(milliseconds: int) -> str:
    total_seconds = max(0, milliseconds) // 1000
    return f"{total_seconds // 60}:{total_seconds % 60:02d}"


def build_default_thumbnail(title: str, width: int = 320, height: int = 180) -> QPixmap:
    pixmap = QPixmap(width, height)
    pixmap.fill(QColor("#27272a"))
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
    painter.setPen(QColor("#3f3f46"))
    painter.drawRect(0, 0, width - 1, height - 1)
    painter.setPen(QColor("#fafafa"))
    font = QFont()
    font.setPointSize(13)
    font.setBold(True)
    painter.setFont(font)
    display_text = (title or "SEM TÍTULO").strip().upper()
    painter.drawText(
        pixmap.rect().adjusted(16, 12, -16, -12),
        Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
        display_text,
    )
    painter.end()
    return pixmap


def song_thumbnail_pixmap(
    title: str,
    thumbnail_path: str | None = None,
    width: int = 320,
    height: int = 180,
) -> QPixmap:
    if thumbnail_path:
        path = Path(thumbnail_path)
        if path.exists():
            loaded = QPixmap(str(path))
            if not loaded.isNull():
                return loaded.scaled(
                    width,
                    height,
                    Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                    Qt.TransformationMode.SmoothTransformation,
                )
    return build_default_thumbnail(title, width, height)


def metronome_click_path() -> Path:
    return application_asset("Click Tracks/New Click -  Cowbell-quarter.wav")


def local_ip_address() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("8.8.8.8", 80))
            return probe.getsockname()[0]
    except OSError:
        try:
            return socket.gethostbyname(socket.gethostname())
        except OSError:
            return "127.0.0.1"


def pad_asset_path(musical_key: str) -> Path | None:
    root = musical_key.strip().casefold().replace("♯", "#").replace("♭", "b")
    root = root.split("/")[0].replace("major", "").replace("minor", "").strip()
    aliases = {"c#": "csus", "db": "csus", "d#": "dsus", "eb": "dsus", "f#": "fsus", "gb": "fsus", "g#": "gsus", "ab": "gsus", "a#": "asus", "bb": "asus"}
    filename = aliases.get(root, root)
    candidate = application_asset(f"Pads/{filename}.m4a")
    return candidate if candidate.exists() else None


CHROMATIC_NOTES = ["C", "C#", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B"]
NOTE_ALIASES = {"Db": "C#", "D#": "Eb", "G#": "Ab", "A#": "Bb"}


def transpose_chord(chord: str, semitones: int) -> str:
    if not chord or chord == "N" or semitones % 12 == 0:
        return chord
    match = re.match(r"^([A-G](?:#|b)?)(.*)$", chord)
    if not match:
        return chord
    note = NOTE_ALIASES.get(match.group(1), match.group(1))
    if note not in CHROMATIC_NOTES:
        return chord
    index = (CHROMATIC_NOTES.index(note) + semitones) % 12
    return CHROMATIC_NOTES[index] + match.group(2)


def key_pitch(key: str) -> int | None:
    match = re.match(r"^([A-G](?:#|b)?)", (key or "").strip())
    if not match:
        return None
    note = NOTE_ALIASES.get(match.group(1), match.group(1))
    return CHROMATIC_NOTES.index(note) if note in CHROMATIC_NOTES else None


def key_delta(original_key: str, custom_key: str) -> int:
    original_pitch = key_pitch(original_key)
    custom_pitch = key_pitch(custom_key)
    if original_pitch is None or custom_pitch is None:
        return 0
    return (custom_pitch - original_pitch + 6) % 12 - 6
