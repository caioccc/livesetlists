"""Funções compartilhadas entre o app e a tela Ao vivo."""
from __future__ import annotations

import re
import socket
import sys
from pathlib import Path

from PySide6.QtSvg import QSvgRenderer
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPixmap, QImage, QIcon
from PySide6.QtWidgets import QPushButton, QLabel, QLineEdit

APP_DIR = Path.home() / ".live-setlists"


def application_asset(name: str) -> Path:
    bundle_root = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1]))
    return bundle_root / "assets" / name

# ===================== SISTEMA DE ÍCONES (Tabler Icons - SVG inline) =====================
# SVGs stroke-based (viewBox 0 0 24 24). "currentColor" é substituído pela cor pedida.
TABLER_SVG = {
    "search": '<circle cx="11" cy="11" r="7"/><path d="m21 21-4.3-4.3"/>',
    "plus": '<path d="M12 5v14M5 12h14"/>',
    "pencil": '<path d="M4 20h4L18.9 9.1a2.4 2.4 0 0 0 0-3.4l-2.6-2.6a2.4 2.4 0 0 0-3.4 0L4 16v4z"/><path d="m14 6 4 4"/>',
    "trash": '<path d="M4 7h16"/><path d="M10 11v6M14 11v6"/><path d="M5 7l1 12a2 2 0 0 0 2 2h8a2 2 0 0 0 2-2l1-12"/><path d="M9 7V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v3"/>',
    "dots": '<circle cx="5" cy="12" r="1.6"/><circle cx="12" cy="12" r="1.6"/><circle cx="19" cy="12" r="1.6"/>',
    "check": '<path d="M5 12l5 5L20 7"/>',
    "refresh": '<path d="M20 11a8 8 0 0 0-14.5-3M4 5v4h4"/><path d="M4 13a8 8 0 0 0 14.5 3m.5 3v-4h-4"/>',
    "upload": '<path d="M4 17v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2"/><path d="M7 9l5-5 5 5"/><path d="M12 4v12"/>',
    "download": '<path d="M4 17v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2"/><path d="M7 11l5 5 5-5"/><path d="M12 4v12"/>',
    "play": '<path d="M7 4v16l13-8z" fill="currentColor" stroke="none"/>',
    "pause": '<path d="M9 5v14M15 5v14" stroke-width="3"/>',
    "stop": '<rect x="6" y="6" width="12" height="12" rx="1.5" fill="currentColor" stroke="none"/>',
    "prev": '<path d="M18 5v14l-9-7z" fill="currentColor" stroke="none"/><path d="M6 5v14" stroke-width="2.5"/>',
    "next": '<path d="M6 5v14l9-7z" fill="currentColor" stroke="none"/><path d="M18 5v14" stroke-width="2.5"/>',
    "volume": '<path d="M15 8a5 5 0 0 1 0 8"/><path d="M17.7 5a9 9 0 0 1 0 14"/><path d="M6 15H4a1 1 0 0 1-1-1v-4a1 1 0 0 1 1-1h2l3.5-4.5a.8.8 0 0 1 1.5.5v13a.8.8 0 0 1-1.5.5z"/>',
    "volume-off": '<path d="M15 8a5 5 0 0 1 1.9 7M8.7 5.2L17 12v3M6 15H4a1 1 0 0 1-1-1v-4a1 1 0 0 1 1-1h2l3.5-4.5a.8.8 0 0 1 1.5.5v3"/><path d="M3 3l18 18"/>',
    "x": '<path d="M18 6L6 18M6 6l12 12"/>',
    "chevron-up": '<path d="M6 15l6-6 6 6"/>',
    "chevron-down": '<path d="M6 9l6 6 6-6"/>',
    "chevron-left": '<path d="M15 6l-6 6 6 6"/>',
    "chevron-right": '<path d="M9 6l6 6-6 6"/>',
    "clock": '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 3"/>',
    "settings": '<path d="M10.3 4.3a1.7 1.7 0 0 1 3.4 0 1.7 1.7 0 0 0 2.6 1.1 1.7 1.7 0 0 1 2.4 2.4 1.7 1.7 0 0 0 1 2.6 1.7 1.7 0 0 1 0 3.4 1.7 1.7 0 0 0-1.1 2.6 1.7 1.7 0 0 1-2.4 2.4 1.7 1.7 0 0 0-2.6 1 1.7 1.7 0 0 1-3.4 0 1.7 1.7 0 0 0-2.6-1.1 1.7 1.7 0 0 1-2.4-2.4 1.7 1.7 0 0 0-1-2.6 1.7 1.7 0 0 1 0-3.4 1.7 1.7 0 0 0 1.1-2.6 1.7 1.7 0 0 1 2.4-2.4 1.7 1.7 0 0 0 2.6-1z"/><circle cx="12" cy="12" r="3"/>',
    "folder": '<path d="M5 4h4l2 3h8a1 1 0 0 1 1 1v10a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1z"/>',
    "music": '<path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/>',
    "link": '<path d="M9 15l6-6"/><path d="M11 6l.5-.5a4 4 0 1 1 5.5 5.5l-2 2a4 4 0 0 1-5.5 0"/><path d="M13 18l-.5.5a4 4 0 1 1-5.5-5.5l2-2a4 4 0 0 1 5.5 0"/>',
    "sparkles": '<path d="M12 3l1.9 5.8L20 10l-5.8 1.9L12 18l-1.9-5.8L4 10l5.8-1.9z"/><path d="M5 3v4M3 5h4"/>',
    "copy": '<rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/>',
    "grip": '<circle cx="9" cy="6" r="1.2"/><circle cx="9" cy="12" r="1.2"/><circle cx="9" cy="18" r="1.2"/><circle cx="15" cy="6" r="1.2"/><circle cx="15" cy="12" r="1.2"/><circle cx="15" cy="18" r="1.2"/>',
    "tablet": '<rect x="5" y="3" width="14" height="18" rx="2"/><path d="M12 17h.01"/>',
    "file": '<path d="M14 3v4a1 1 0 0 0 1 1h4"/><path d="M17 21H7a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h7l5 5v11a2 2 0 0 1-2 2z"/>',
    "list": '<path d="M9 6h11M9 12h11M9 18h11"/><path d="M4 6h.01M4 12h.01M4 18h.01"/>',
    "repeat": '<path d="M17 2l4 4-4 4"/><path d="M3 11v-1a4 4 0 0 1 4-4h14"/><path d="M7 22l-4-4 4-4"/><path d="M21 13v1a4 4 0 0 1-4 4H3"/>',
    "mic": '<rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0 0 14 0"/><path d="M12 18v3"/>',
    "headphones": '<path d="M4 14v-2a8 8 0 0 1 16 0v2"/><rect x="3" y="14" width="4" height="6" rx="1"/><rect x="17" y="14" width="4" height="6" rx="1"/>',
    "bolt": '<path d="M13 2L4 14h7l-2 8 9-12h-7z"/>',
    "eye": '<path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7-10-7-10-7z"/><circle cx="12" cy="12" r="3"/>',
    "star": '<path d="M12 3l2.9 6 6.1.9-4.5 4.3 1 6.1L12 17.8 6.5 20.3l1-6.1L3 9.9l6.1-.9z"/>',
    "alert": '<path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"/><path d="M12 9v4M12 17h.01"/>',
    "wifi": '<path d="M2 8.8a15 15 0 0 1 20 0M5 12.5a10 10 0 0 1 14 0M8.5 16.2a5 5 0 0 1 7 0M12 20h.01"/>',
    "check-circle": '<circle cx="12" cy="12" r="9"/><path d="m8.5 12.5 2.5 2.5 4.5-5"/>',
    "info": '<circle cx="12" cy="12" r="9"/><path d="M12 11v5M12 8h.01"/>',
}

_ICON_CACHE: dict[tuple, QIcon] = {}

def make_icon(name: str, color: str = "#f4f4f5", size: int = 18) -> QIcon:
    """Renderiza um SVG do Tabler Icons como QIcon na cor/tamanho pedidos."""
    key = (name, color, size)
    if key in _ICON_CACHE:
        return _ICON_CACHE[key]
    body = TABLER_SVG.get(name)
    if not body:
        return QIcon()
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{size}" height="{size}" '
        f'viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="2" '
        f'stroke-linecap="round" stroke-linejoin="round">{body}</svg>'
    )
    renderer = QSvgRenderer(bytearray(svg, "utf-8"))
    image = QImage(size, size, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    renderer.render(painter)
    painter.end()
    icon = QIcon(QPixmap.fromImage(image))
    _ICON_CACHE[key] = icon
    return icon

def icon_button(name: str, text: str = "", tooltip: str = "", color: str = "#f4f4f5",
                size: int = 18) -> QPushButton:
    """Botão com ícone SVG à esquerda do texto."""
    btn = QPushButton(text)
    btn.setIcon(make_icon(name, color, size))
    if tooltip:
        btn.setToolTip(tooltip)
    return btn

def set_search_icon(line_edit: "QLineEdit", color: str = "#a1a1aa") -> None:
    """Adiciona a lupa dentro do campo de busca (posição inicial)."""
    line_edit.addAction(make_icon("search", color, 16), QLineEdit.LeadingPosition)

def ensure_check_icon() -> str:
    """Gera um PNG de check branco para o checkbox e retorna o caminho."""
    icons_dir = APP_DIR / "icons"
    icons_dir.mkdir(parents=True, exist_ok=True)
    target = icons_dir / "check_white.png"
    if not target.exists():
        svg = (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="20" height="20" '
            f'viewBox="0 0 24 24" fill="none" stroke="#ffffff" stroke-width="3" '
            f'stroke-linecap="round" stroke-linejoin="round">{TABLER_SVG["check"]}</svg>'
        )
        renderer = QSvgRenderer(bytearray(svg, "utf-8"))
        image = QImage(20, 20, QImage.Format.Format_ARGB32)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        renderer.render(painter)
        painter.end()
        image.save(str(target))
    return str(target).replace("\\", "/")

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
