from __future__ import annotations

import sqlite3
import sys
import os
import time
import re
import json
import threading
import socket
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import requests
import loops
try:
    import yt_dlp
except ImportError:
    yt_dlp = None
from PySide6.QtCore import QAbstractTableModel, QThread, QModelIndex, QObject, QPointF, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QAction, QColor, QFont, QGuiApplication, QIcon, QKeySequence, QPainter, QPen, QPixmap, QShortcut
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer, QSoundEffect
from PySide6.QtWidgets import (
    QPlainTextEdit,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QAbstractItemView,
    QGridLayout,
    QHeaderView,
    QHBoxLayout,
    QBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QProgressBar,
    QSlider,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QStyle,
    QTabWidget,
    QTableView,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

try:
    from .chordify_client import fetch_chordify, open_chordify_login, youtube_id_from_filename
except ImportError:
    from chordify_client import fetch_chordify, open_chordify_login, youtube_id_from_filename

try:
    from .sync_server import SyncServer
except ImportError:
    from sync_server import SyncServer

try:
    import qrcode
except ImportError:
    qrcode = None

APP_DIR = Path.home() / ".live-setlists"
APP_DIR.mkdir(parents=True, exist_ok=True)
DATABASE_PATH = APP_DIR / "live-setlists.sqlite3"
API_URL = os.getenv("YOUTUBE_API_URL", "http://localhost:8000").rstrip("/")
PROJECT_DOWNLOADS_DIR = Path(__file__).resolve().parents[1] / "downloads" / "mp3"
if getattr(sys, "_MEIPASS", None):
    PROJECT_DOWNLOADS_DIR = Path(sys.executable).resolve().parents[2] / "downloads" / "mp3"
DOWNLOADS_DIR = Path(os.getenv("YOUTUBE_DOWNLOADS_DIR") or PROJECT_DOWNLOADS_DIR)
DOWNLOADS_DIR.mkdir(parents=True, exist_ok=True)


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


def sync_id_for_file(file_path: str) -> str:
    name = Path(file_path).name.strip().casefold()
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"live-setlists:{name}"))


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


class Database:
    def __init__(self, path: Path = DATABASE_PATH) -> None:
        self.connection = sqlite3.connect(path)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA foreign_keys = ON")
        self.connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS songs (
                id INTEGER PRIMARY KEY,
                file_path TEXT UNIQUE NOT NULL,
                title TEXT NOT NULL,
                artist TEXT DEFAULT '',
                duration_ms INTEGER DEFAULT 0,
                youtube_id TEXT,
                youtube_url TEXT,
                bpm REAL,
                musical_key TEXT,
                thumbnail TEXT
            );
            CREATE TABLE IF NOT EXISTS sections (
                id INTEGER PRIMARY KEY,
                song_id INTEGER NOT NULL REFERENCES songs(id) ON DELETE CASCADE,
                name TEXT NOT NULL,
                start_ms INTEGER NOT NULL,
                end_ms INTEGER,
                position INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS song_chords (
                id INTEGER PRIMARY KEY,
                song_id INTEGER NOT NULL REFERENCES songs(id) ON DELETE CASCADE,
                note TEXT NOT NULL,
                note_fmt TEXT NOT NULL,
                start_seconds REAL NOT NULL,
                end_seconds REAL NOT NULL,
                tempo INTEGER
            );
            CREATE TABLE IF NOT EXISTS setlists (
                id INTEGER PRIMARY KEY,
                name TEXT UNIQUE NOT NULL,
                notes TEXT DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS performance_runs (
                id INTEGER PRIMARY KEY,
                setlist_id INTEGER NOT NULL REFERENCES setlists(id),
                started_at TEXT NOT NULL,
                finished_at TEXT,
                duration_ms INTEGER DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS performance_events (
                id INTEGER PRIMARY KEY,
                run_id INTEGER NOT NULL REFERENCES performance_runs(id) ON DELETE CASCADE,
                song_id INTEGER NOT NULL REFERENCES songs(id),
                started_at TEXT NOT NULL,
                finished_at TEXT,
                duration_ms INTEGER DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS setlist_songs (
                setlist_id INTEGER NOT NULL REFERENCES setlists(id) ON DELETE CASCADE,
                song_id INTEGER NOT NULL REFERENCES songs(id) ON DELETE CASCADE,
                position INTEGER NOT NULL,
                PRIMARY KEY (setlist_id, song_id)
            );
            CREATE TABLE IF NOT EXISTS sync_setlists (
                setlist_id INTEGER PRIMARY KEY REFERENCES setlists(id) ON DELETE CASCADE
            );
            """
        )
        song_columns = {
            row["name"]
            for row in self.connection.execute("PRAGMA table_info(songs)").fetchall()
        }
        if "original_key" not in song_columns:
            self.connection.execute("ALTER TABLE songs ADD COLUMN original_key TEXT")
            self.connection.execute(
                "UPDATE songs SET original_key = musical_key WHERE musical_key IS NOT NULL"
            )
        if "source" not in song_columns:
            self.connection.execute("ALTER TABLE songs ADD COLUMN source TEXT DEFAULT 'youtube'")
            self.connection.execute(
                "UPDATE songs SET source = 'youtube' WHERE source IS NULL OR source = ''"
            )
        if "stage_notes" not in song_columns:
            self.connection.execute("ALTER TABLE songs ADD COLUMN stage_notes TEXT DEFAULT ''")
        if "loop_path" not in song_columns:
            self.connection.execute("ALTER TABLE songs ADD COLUMN loop_path TEXT DEFAULT ''")
        if "loop_volume" not in song_columns:
            self.connection.execute("ALTER TABLE songs ADD COLUMN loop_volume INTEGER DEFAULT 80")
        if "sync_id" not in song_columns:
            self.connection.execute("ALTER TABLE songs ADD COLUMN sync_id TEXT")
            for row in self.connection.execute("SELECT id, file_path FROM songs").fetchall():
                self.connection.execute(
                    "UPDATE songs SET sync_id = ? WHERE id = ?",
                    (sync_id_for_file(row["file_path"]), row["id"]),
                )
        empty_sync_rows = self.connection.execute(
            "SELECT id, file_path FROM songs WHERE sync_id IS NULL OR sync_id = ''"
        ).fetchall()
        for row in empty_sync_rows:
            self.connection.execute(
                "UPDATE songs SET sync_id = ? WHERE id = ?",
                (sync_id_for_file(row["file_path"]), row["id"]),
            )
        setlist_columns = {
            row["name"]
            for row in self.connection.execute("PRAGMA table_info(setlists)").fetchall()
        }
        if "sync_id" not in setlist_columns:
            self.connection.execute("ALTER TABLE setlists ADD COLUMN sync_id TEXT")
        for row in self.connection.execute(
            "SELECT id FROM setlists WHERE sync_id IS NULL OR sync_id = ''"
        ).fetchall():
            self.connection.execute(
                "UPDATE setlists SET sync_id = ? WHERE id = ?",
                (str(uuid.uuid4()), row["id"]),
            )
        self.connection.execute(
            """
            DELETE FROM performance_events
            WHERE run_id IN (
                SELECT id FROM performance_runs
                WHERE NOT EXISTS (
                    SELECT 1 FROM setlist_songs
                    WHERE setlist_songs.setlist_id = performance_runs.setlist_id
                )
            )
            """
        )
        self.connection.execute(
            """
            DELETE FROM performance_runs
            WHERE NOT EXISTS (
                SELECT 1 FROM setlist_songs
                WHERE setlist_songs.setlist_id = performance_runs.setlist_id
            )
            """
        )
        self.connection.execute(
            """
            DELETE FROM setlists
            WHERE NOT EXISTS (
                SELECT 1 FROM setlist_songs WHERE setlist_songs.setlist_id = setlists.id
            )
            """
        )
        self.connection.commit()
        self.scan_downloads()

    def songs(self) -> list[sqlite3.Row]:
        return self.connection.execute("SELECT * FROM songs ORDER BY title COLLATE NOCASE").fetchall()

    def scan_downloads(self) -> int:
        imported = 0
        paths = sorted(DOWNLOADS_DIR.glob("*.mp3"))
        by_name = {path.name.casefold(): path for path in paths}
        by_video_id = {
            video_id: path
            for path in paths
            if (video_id := youtube_id_from_filename(path.name))
        }
        for row in self.connection.execute(
            "SELECT id, file_path, youtube_id FROM songs WHERE file_path IS NOT NULL"
        ).fetchall():
            current = Path(row["file_path"])
            replacement = by_name.get(current.name.casefold()) or by_video_id.get(
                (row["youtube_id"] or "").strip()
            )
            if replacement and not current.is_file() and replacement != current:
                self.connection.execute(
                    "UPDATE songs SET file_path = ?, sync_id = ? WHERE id = ?",
                    (str(replacement), sync_id_for_file(str(replacement)), row["id"]),
                )
        for path in paths:
            if not self.connection.execute(
                "SELECT 1 FROM songs WHERE file_path = ?", (str(path),)
            ).fetchone():
                self.import_song(str(path))
                imported += 1
        self.connection.commit()
        return imported

    def song(self, song_id: int) -> sqlite3.Row | None:
        return self.connection.execute("SELECT * FROM songs WHERE id = ?", (song_id,)).fetchone()

    def create_song(
        self,
        title: str,
        artist: str = "",
        bpm: float | None = None,
        musical_key: str | None = None,
        thumbnail: str | None = None,
    ) -> int:
        placeholder_path = f"created://{uuid.uuid4()}"
        cursor = self.connection.execute(
            """
            INSERT INTO songs (file_path, title, artist, bpm, musical_key, original_key, thumbnail, source)
            VALUES (?, ?, ?, ?, ?, ?, ?, 'created')
            """,
            (
                placeholder_path,
                title.strip(),
                artist.strip(),
                bpm,
                (musical_key or "").strip() or None,
                (musical_key or "").strip() or None,
                (thumbnail or "").strip() or None,
            ),
        )
        self.connection.commit()
        return int(cursor.lastrowid)

    def create_youtube_song(self, metadata: dict[str, Any], audio_path: str | None = None) -> int:
        video_id = str(metadata.get("video_id") or metadata.get("id") or "").strip()
        if not video_id:
            raise ValueError("YouTube ID não informado.")
        existing = self.connection.execute(
            "SELECT id FROM songs WHERE youtube_id = ?", (video_id,)
        ).fetchone()
        if existing:
            song_id = int(existing["id"])
            if audio_path:
                self.connection.execute(
                    "UPDATE songs SET file_path = ?, sync_id = ? WHERE id = ?",
                    (audio_path, sync_id_for_file(audio_path), song_id)
                )
            self.connection.execute(
                "UPDATE songs SET title = ?, artist = ?, youtube_url = ?, thumbnail = ?, source = 'youtube' WHERE id = ?",
                (metadata.get("title") or "Sem título", metadata.get("channel") or "",
                 metadata.get("url") or f"https://www.youtube.com/watch?v={video_id}",
                 metadata.get("thumbnail_path") or metadata.get("thumbnail"), song_id),
            )
            self.connection.commit()
            return song_id
        file_path = audio_path or f"youtube://{video_id}"
        cursor = self.connection.execute(
            """INSERT INTO songs
               (file_path, title, artist, duration_ms, youtube_id, youtube_url, thumbnail, source, sync_id)
               VALUES (?, ?, ?, ?, ?, ?, ?, 'youtube', ?)""",
            (file_path, metadata.get("title") or "Sem título", metadata.get("channel") or "",
             int(float(metadata.get("duration") or 0) * 1000), video_id,
             metadata.get("url") or f"https://www.youtube.com/watch?v={video_id}",
             metadata.get("thumbnail_path") or metadata.get("thumbnail"),
             sync_id_for_file(file_path)),
        )
        self.connection.commit()
        return int(cursor.lastrowid)

    def update_song_details(
        self,
        song_id: int,
        title: str,
        artist: str,
        bpm: float | None,
        original_key: str | None,
        custom_key: str | None,
        thumbnail: str | None,
    ) -> None:
        self.connection.execute(
            """
            UPDATE songs
            SET title = ?, artist = ?, bpm = ?, original_key = ?, musical_key = ?, thumbnail = ?
            WHERE id = ?
            """,
            (
                title.strip(),
                artist.strip(),
                bpm,
                (original_key or "").strip() or None,
                (custom_key or "").strip() or None,
                (thumbnail or "").strip() or None,
                song_id,
            ),
        )
        self.connection.commit()

    def delete_songs(self, song_ids: list[int]) -> int:
        ids = [int(song_id) for song_id in song_ids]
        if not ids:
            return 0
        placeholders = ",".join("?" for _ in ids)
        associated = self.connection.execute(
            f"""
            SELECT DISTINCT setlists.name
            FROM setlists
            JOIN setlist_songs ON setlist_songs.setlist_id = setlists.id
            WHERE setlist_songs.song_id IN ({placeholders})
            ORDER BY setlists.name COLLATE NOCASE
            """,
            ids,
        ).fetchall()
        if associated:
            names = ", ".join(row["name"] for row in associated)
            raise ValueError(f"Remova primeiro as setlists associadas: {names}.")
        self.connection.execute(
            f"DELETE FROM performance_events WHERE song_id IN ({placeholders})",
            ids,
        )
        cursor = self.connection.execute(
            f"DELETE FROM songs WHERE id IN ({placeholders})",
            ids,
        )
        self.connection.commit()
        return int(cursor.rowcount)

    def update_stage_notes(self, song_id: int, notes: str) -> None:
        self.connection.execute("UPDATE songs SET stage_notes = ? WHERE id = ?", (notes, song_id))
        self.connection.commit()

    def update_song_duration(self, song_id: int, duration_ms: int) -> None:
        if duration_ms <= 0:
            return
        self.connection.execute(
            "UPDATE songs SET duration_ms = ? WHERE id = ?",
            (duration_ms, song_id),
        )
        self.connection.commit()

    def setlist_duration_ms(self, setlist_id: int) -> int:
        row = self.connection.execute(
            """
            SELECT COALESCE(SUM(s.duration_ms), 0) AS total
            FROM setlist_songs ss JOIN songs s ON s.id = ss.song_id
            WHERE ss.setlist_id = ?
            """,
            (setlist_id,),
        ).fetchone()
        return int(row["total"] or 0)

    def start_performance(self, setlist_id: int) -> int:
        cursor = self.connection.execute(
            "INSERT INTO performance_runs (setlist_id, started_at) VALUES (?, datetime('now'))",
            (setlist_id,),
        )
        self.connection.commit()
        return int(cursor.lastrowid)

    def finish_performance(self, run_id: int, duration_ms: int) -> None:
        self.connection.execute(
            "UPDATE performance_runs SET finished_at = datetime('now'), duration_ms = ? WHERE id = ?",
            (duration_ms, run_id),
        )
        self.connection.commit()

    def start_performance_event(self, run_id: int, song_id: int) -> int:
        cursor = self.connection.execute(
            "INSERT INTO performance_events (run_id, song_id, started_at) VALUES (?, ?, datetime('now'))",
            (run_id, song_id),
        )
        self.connection.commit()
        return int(cursor.lastrowid)

    def finish_performance_event(self, event_id: int, duration_ms: int) -> None:
        self.connection.execute(
            "UPDATE performance_events SET finished_at = datetime('now'), duration_ms = ? WHERE id = ?",
            (duration_ms, event_id),
        )
        self.connection.commit()

    def performance_history(self, limit: int = 20) -> list[sqlite3.Row]:
        return self.connection.execute(
            """
            SELECT pr.*, sl.name AS setlist_name
            FROM performance_runs pr JOIN setlists sl ON sl.id = pr.setlist_id
            ORDER BY pr.id DESC LIMIT ?
            """,
            (limit,),
        ).fetchall()

    def import_song(self, file_path: str, metadata: dict[str, Any] | None = None) -> int:
        path = Path(file_path)
        existing = self.connection.execute("SELECT id FROM songs WHERE file_path = ?", (str(path),)).fetchone()
        if existing:
            return int(existing["id"])
        metadata = metadata or {}
        cursor = self.connection.execute(
            """
            INSERT INTO songs
                (file_path, title, artist, youtube_id, youtube_url, thumbnail, sync_id, source)
            VALUES (?, ?, ?, ?, ?, ?, ?, 'youtube')
            """,
            (
                str(path),
                metadata.get("title") or path.stem,
                metadata.get("channel") or "",
                metadata.get("video_id"),
                metadata.get("url"),
                metadata.get("thumbnail"),
                sync_id_for_file(str(path)),
            ),
        )
        self.connection.commit()
        return int(cursor.lastrowid)

    def set_song_loop(self, song_id: int, loop_path: str, volume: int) -> None:
        self.connection.execute(
            "UPDATE songs SET loop_path = ?, loop_volume = ? WHERE id = ?", (loop_path, volume, song_id)
        )
        self.connection.commit()

    def sections(self, song_id: int) -> list[sqlite3.Row]:
        return self.connection.execute(
            "SELECT * FROM sections WHERE song_id = ? ORDER BY start_ms ASC, id ASC", (song_id,)
        ).fetchall()

    def update_song_metadata(
        self,
        song_id: int,
        bpm: float | None,
        musical_key: str,
        original_key: str | None = None,
    ) -> None:
        if original_key is None:
            self.connection.execute(
                "UPDATE songs SET bpm = ?, musical_key = ? WHERE id = ?",
                (bpm, musical_key, song_id),
            )
            self.connection.commit()
            return
        self.connection.execute(
            "UPDATE songs SET bpm = ?, original_key = ?, musical_key = ? WHERE id = ?",
            (bpm, original_key, musical_key, song_id),
        )
        self.connection.commit()

    def update_chordify_metadata(
        self, song_id: int, bpm: float | None, original_key: str
    ) -> None:
        row = self.song(song_id)
        if not row:
            return
        current_original = row["original_key"] or ""
        current_custom = row["musical_key"] or ""
        custom_was_original = not current_custom or current_custom == current_original
        custom_key = original_key if custom_was_original else current_custom
        self.update_song_metadata(song_id, bpm, custom_key, original_key)

    def song_chords(self, song_id: int) -> list[sqlite3.Row]:
        return self.connection.execute(
            "SELECT * FROM song_chords WHERE song_id = ? ORDER BY start_seconds", (song_id,)
        ).fetchall()

    def replace_chords(self, song_id: int, chords: list[dict[str, Any]]) -> None:
        self.connection.execute("DELETE FROM song_chords WHERE song_id = ?", (song_id,))
        self.connection.executemany(
            """
            INSERT INTO song_chords
                (song_id, note, note_fmt, start_seconds, end_seconds, tempo)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            [
                (song_id, item["note"], item["note_fmt"], item["start"], item["end"], item.get("tempo"))
                for item in chords
            ],
        )
        self.connection.commit()

    def add_section(self, song_id: int, name: str, start_ms: int, end_ms: int | None) -> None:
        position = self.connection.execute(
            "SELECT COALESCE(MAX(position), -1) + 1 FROM sections WHERE song_id = ?", (song_id,)
        ).fetchone()[0]
        self.connection.execute(
            "INSERT INTO sections (song_id, name, start_ms, end_ms, position) VALUES (?, ?, ?, ?, ?)",
            (song_id, name, start_ms, end_ms, position),
        )
        self.connection.commit()

    def delete_section(self, section_id: int) -> None:
        self.connection.execute("DELETE FROM sections WHERE id = ?", (section_id,))
        self.connection.commit()

    def move_section(self, section_id: int, start_ms: int) -> None:
        self.connection.execute("UPDATE sections SET start_ms = ? WHERE id = ?", (start_ms, section_id))
        song_id = self.connection.execute(
            "SELECT song_id FROM sections WHERE id = ?", (section_id,)
        ).fetchone()["song_id"]
        ordered_ids = self.connection.execute(
            "SELECT id FROM sections WHERE song_id = ? ORDER BY start_ms ASC, id ASC", (song_id,)
        ).fetchall()
        self.connection.executemany(
            "UPDATE sections SET position = ? WHERE id = ?",
            [(position, row["id"]) for position, row in enumerate(ordered_ids)],
        )
        self.connection.commit()

    def replace_sections(self, song_id: int, sections: list[tuple[str, int]]) -> None:
        self.connection.execute("DELETE FROM sections WHERE song_id = ?", (song_id,))
        self.connection.executemany(
            """
            INSERT INTO sections (song_id, name, start_ms, end_ms, position)
            VALUES (?, ?, ?, NULL, ?)
            """,
            [(song_id, name, start_ms, position) for position, (name, start_ms) in enumerate(sections)],
        )
        self.connection.commit()

    def setlists(self) -> list[sqlite3.Row]:
        return self.connection.execute("SELECT * FROM setlists ORDER BY name COLLATE NOCASE").fetchall()

    def synchronized_setlist_ids(self) -> set[int]:
        return {
            int(row["setlist_id"])
            for row in self.connection.execute("SELECT setlist_id FROM sync_setlists").fetchall()
        }

    def synchronized_songs_missing_audio(self) -> list[sqlite3.Row]:
        return self.connection.execute(
            """
            SELECT DISTINCT s.title, s.file_path
            FROM songs s
            JOIN setlist_songs members ON members.song_id = s.id
            JOIN sync_setlists selected ON selected.setlist_id = members.setlist_id
            ORDER BY s.title COLLATE NOCASE
            """
        ).fetchall()

    def set_setlist_synchronized(self, setlist_id: int, synchronized: bool) -> None:
        if synchronized:
            self.connection.execute(
                "INSERT OR IGNORE INTO sync_setlists (setlist_id) VALUES (?)", (setlist_id,)
            )
        else:
            self.connection.execute("DELETE FROM sync_setlists WHERE setlist_id = ?", (setlist_id,))
        self.connection.commit()

    def create_setlist(self, name: str) -> int:
        cursor = self.connection.execute(
            "INSERT INTO setlists (name, sync_id) VALUES (?, ?)",
            (name, str(uuid.uuid4())),
        )
        self.connection.commit()
        return int(cursor.lastrowid)

    def delete_setlist(self, setlist_id: int) -> None:
        self.connection.execute("DELETE FROM setlists WHERE id = ?", (setlist_id,))
        self.connection.commit()

    def setlist_song_count(self, setlist_id: int) -> int:
        row = self.connection.execute(
            "SELECT COUNT(*) AS count FROM setlist_songs WHERE setlist_id = ?", (setlist_id,)
        ).fetchone()
        return int(row["count"] or 0)

    def rename_setlist(self, setlist_id: int, name: str) -> None:
        self.connection.execute("UPDATE setlists SET name = ? WHERE id = ?", (name, setlist_id))
        self.connection.commit()

    def setlist_songs(self, setlist_id: int) -> list[sqlite3.Row]:
        return self.connection.execute(
            """
            SELECT s.* FROM setlist_songs ss JOIN songs s ON s.id = ss.song_id
            WHERE ss.setlist_id = ? ORDER BY ss.position
            """,
            (setlist_id,),
        ).fetchall()

    def add_to_setlist(self, setlist_id: int, song_id: int) -> None:
        position = self.connection.execute(
            "SELECT COALESCE(MAX(position), -1) + 1 FROM setlist_songs WHERE setlist_id = ?", (setlist_id,)
        ).fetchone()[0]
        self.connection.execute(
            "INSERT OR IGNORE INTO setlist_songs (setlist_id, song_id, position) VALUES (?, ?, ?)",
            (setlist_id, song_id, position),
        )
        self.connection.commit()

    def remove_from_setlist(self, setlist_id: int, song_id: int) -> None:
        self.connection.execute(
            "DELETE FROM setlist_songs WHERE setlist_id = ? AND song_id = ?", (setlist_id, song_id)
        )
        self.connection.commit()

    def move_in_setlist(self, setlist_id: int, song_id: int, direction: int) -> None:
        rows = self.connection.execute(
            "SELECT song_id FROM setlist_songs WHERE setlist_id = ? ORDER BY position", (setlist_id,)
        ).fetchall()
        ids = [row["song_id"] for row in rows]
        index = ids.index(song_id)
        target = index + direction
        if target < 0 or target >= len(ids):
            return
        ids[index], ids[target] = ids[target], ids[index]
        self.connection.executemany(
            "UPDATE setlist_songs SET position = ? WHERE setlist_id = ? AND song_id = ?",
            [(position, setlist_id, current_id) for position, current_id in enumerate(ids)],
        )
        self.connection.commit()


class SongModel(QAbstractTableModel):
    HEADERS = ["Título", "Artista", "Tom original", "Tom customizado", "Arquivo"]

    def __init__(self, database: Database) -> None:
        super().__init__()
        self.database = database
        self.rows: list[sqlite3.Row] = []
        self.reload()

    def reload(self) -> None:
        self.beginResetModel()
        self.rows = self.database.songs()
        self.endResetModel()

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.HEADERS)

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> object:
        if not index.isValid() or role != Qt.ItemDataRole.DisplayRole:
            return None
        row = self.rows[index.row()]
        values = (
            row["title"],
            row["artist"],
            row["original_key"] or "—",
            row["musical_key"] or "—",
            row["file_path"],
        )
        return values[index.column()]

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole) -> object:
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            return self.HEADERS[section]
        return None


class SearchWorker(QObject):
    finished = Signal(list)
    failed = Signal(str)

    def __init__(self, query: str) -> None:
        super().__init__()
        self.query = query

    def run(self) -> None:
        try:
            if yt_dlp is not None:
                options = {"quiet": True, "no_warnings": True, "extract_flat": "in_playlist", "skip_download": True}
                with yt_dlp.YoutubeDL(options) as downloader:
                    data = downloader.extract_info(f"ytsearch50:{self.query}", download=False)
                results = []
                for entry in (data or {}).get("entries", []):
                    if not entry or not entry.get("id"):
                        continue
                    duration = entry.get("duration")
                    if isinstance(duration, (int, float)):
                        duration = int(duration)
                    results.append(
                        {
                            "id": entry.get("id"),
                            "video_id": entry.get("id"),
                            "title": entry.get("title") or "Sem título",
                            "channel": entry.get("channel") or entry.get("uploader") or "Canal desconhecido",
                            "duration": duration,
                            "thumbnail": entry.get("thumbnail") or f"https://i.ytimg.com/vi/{entry['id']}/hqdefault.jpg",
                            "url": f"https://www.youtube.com/watch?v={entry['id']}",
                        }
                    )
                self.finished.emit(results)
                return
            response = requests.get(
                f"{API_URL}/api/search", params={"query": self.query}, timeout=60
            )
            payload = response.json()
            if not response.ok:
                raise RuntimeError(payload.get("detail", "Falha ao buscar músicas."))
            self.finished.emit(payload["results"])
        except Exception as exc:
            self.failed.emit(str(exc))

class DownloadWorker(QObject):
    progress = Signal(dict)
    finished = Signal(dict)
    failed = Signal(str)

    def __init__(self, items: list[dict[str, Any]], download_mp3: bool = False) -> None:
        super().__init__()
        self.items = items
        self.download_mp3 = download_mp3

    @staticmethod
    def _download_thumbnail(item: dict[str, Any]) -> str | None:
        urls = []
        if item.get("thumbnail"):
            urls.append(str(item["thumbnail"]).strip())
        video_id = str(item.get("video_id") or "").strip()
        if video_id:
            urls.extend([
                f"https://i.ytimg.com/vi/{video_id}/maxresdefault.jpg",
                f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg",
            ])
        target_dir = APP_DIR / "thumbnails"
        target_dir.mkdir(parents=True, exist_ok=True)
        for url in dict.fromkeys(urls):
            try:
                response = requests.get(url, timeout=20, headers={"User-Agent": "Mozilla/5.0"})
                response.raise_for_status()
                if not response.headers.get("Content-Type", "").startswith("image/") or len(response.content) < 1024:
                    continue
                content_type = response.headers.get("Content-Type", "image/jpeg").split(";")[0]
                extension = {"image/png": ".png", "image/webp": ".webp", "image/jpeg": ".jpg"}.get(content_type, ".jpg")
                target = target_dir / f"{item['video_id']}{extension}"
                target.write_bytes(response.content)
                return str(target)
            except Exception:
                continue
        return None

    @staticmethod
    def _download_audio(item: dict[str, Any]) -> str | None:
        if yt_dlp is None:
            raise RuntimeError("yt-dlp não está instalado; não é possível baixar o MP3.")
        options = {
            "format": "bestaudio/best",
            "outtmpl": str(DOWNLOADS_DIR / "%(title).200s [%(id)s].%(ext)s"),
            "noplaylist": True, "quiet": True, "no_warnings": True,
            "postprocessors": [{"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "192"}],
        }
        with yt_dlp.YoutubeDL(options) as downloader:
            downloader.download([item.get("url") or f"https://www.youtube.com/watch?v={item['video_id']}"])
        matches = [path for path in DOWNLOADS_DIR.glob("*.mp3") if youtube_id_from_filename(path.name) == item["video_id"]]
        return str(max(matches, key=lambda path: path.stat().st_mtime)) if matches else None

    def run(self) -> None:
        processed: list[dict[str, Any]] = []
        try:
            total = len(self.items)
            for index, original in enumerate(self.items):
                item = dict(original)
                video_id = str(item.get("video_id") or item.get("id") or "").strip()
                if not video_id:
                    raise RuntimeError("Item sem ID do YouTube.")
                item["video_id"] = video_id
                item["url"] = item.get("url") or f"https://www.youtube.com/watch?v={video_id}"
                self.progress.emit({"status": "processando informações", "completed": index, "total": total})
                item["thumbnail_path"] = self._download_thumbnail(item)
                item["audio_path"] = None
                item["audio_error"] = None
                if self.download_mp3:
                    try:
                        item["audio_path"] = self._download_audio(item)
                        if not item["audio_path"]:
                            item["audio_error"] = "O yt-dlp não retornou um arquivo MP3."
                    except Exception as exc:
                        item["audio_error"] = str(exc)
                try:
                    # Consulta sempre executada, mesmo se o download do MP3 falhar ou estiver desativado.
                    chordify = fetch_chordify(video_id)
                    item["chordify"] = {
                        "bpm": chordify.get("bpm"),
                        "musical_key": chordify.get("musical_key") or "",
                        "chords": chordify.get("chords") or [],
                    }
                    item["chordify_error"] = None
                except Exception as exc:
                    item["chordify"] = None
                    item["chordify_error"] = str(exc)
                processed.append(item)
                self.progress.emit({"status": "concluído", "completed": index + 1, "total": total})
            self.finished.emit({"status": "completed", "items": processed, "download_mp3": self.download_mp3})
        except Exception as exc:
            self.failed.emit(str(exc))

def normalize_download_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    normalized = []
    for item in items:
        video_id = item.get("video_id") or item.get("id")
        if not video_id:
            raise ValueError("Um resultado da busca não possui YouTube ID válido.")
        normalized.append(
            {
                "video_id": video_id,
                "title": item.get("title") or "Sem título",
                "channel": item.get("channel") or "Canal desconhecido",
                "duration": item.get("duration"),
                "thumbnail": item.get("thumbnail"),
            }
        )
    return normalized


class SearchPage(QWidget):
    song_downloaded = Signal()

    def __init__(self, database: Database) -> None:
        super().__init__()
        self.database = database
        self.results: list[dict[str, Any]] = []
        self.search_thread: QThread | None = None
        self.download_thread: QThread | None = None
        self.search_worker: SearchWorker | None = None
        self.download_worker: DownloadWorker | None = None
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Artista, música ou gênero")
        self.search_button = QPushButton("Buscar")
        self.download_button = QPushButton("Adicionar músicas selecionadas")
        self.download_mp3_switch = QCheckBox("Baixar também o MP3")
        self.download_mp3_switch.setChecked(False)
        self.download_mp3_switch.hide()
        self.download_mp3_switch.setStyleSheet("QCheckBox { spacing: 10px; font-size: 13px; padding: 6px; } QCheckBox::indicator { width: 22px; height: 22px; } QCheckBox::indicator:unchecked { background: #27272a; border: 2px solid #71717a; border-radius: 5px; } QCheckBox::indicator:checked { background: #16a34a; border: 2px solid #22c55e; border-radius: 5px; }")
        self.status_label = QLabel("Busque no YouTube; os dados do Chordify serão consultados ao adicionar.")
        self.cards = QVBoxLayout()
        self.cards.setAlignment(Qt.AlignmentFlag.AlignTop)
        content = QWidget()
        content.setLayout(self.cards)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(content)
        top = QHBoxLayout()
        top.addWidget(self.search_input)
        top.addWidget(self.search_button)
        actions = QHBoxLayout()
        actions.addWidget(self.download_button)
        actions.addWidget(self.download_mp3_switch)
        actions.addWidget(self.status_label)
        actions.addStretch()
        layout = QVBoxLayout(self)
        layout.addLayout(top)
        layout.addLayout(actions)
        layout.addWidget(scroll)
        self.search_button.clicked.connect(self.search)
        self.search_input.returnPressed.connect(self.search)
        self.download_button.clicked.connect(self.download_selected)
        self.download_button.setEnabled(False)

    def search(self) -> None:
        query = self.search_input.text().strip()
        if len(query) < 2:
            self.status_label.setText("Digite pelo menos 2 caracteres.")
            return
        self.search_button.setEnabled(False)
        self.status_label.setText("Buscando...")
        self.clear_cards()
        self.search_thread = QThread()
        self.search_worker = SearchWorker(query)
        self.search_worker.moveToThread(self.search_thread)
        self.search_thread.started.connect(self.search_worker.run)
        self.search_worker.finished.connect(self.show_results)
        self.search_worker.failed.connect(self.show_error)
        self.search_worker.finished.connect(self.finish_search)
        self.search_worker.failed.connect(self.finish_search)
        self.search_thread.start()

    def finish_search(self, *_: object) -> None:
        self.search_button.setEnabled(True)
        if self.search_thread:
            self.search_thread.quit()
            self.search_thread.wait()
            self.search_thread = None
            self.search_worker = None

    def show_error(self, message: str) -> None:
        self.status_label.setText(message)

    def clear_cards(self) -> None:
        while self.cards.count():
            item = self.cards.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

    def show_results(self, items: list[dict[str, Any]]) -> None:
        self.results = items
        for item in items:
            card = QFrame()
            card.setObjectName("SearchResultCard")
            card.setCursor(Qt.CursorShape.PointingHandCursor)
            card.setStyleSheet("QFrame#SearchResultCard { background: #1c1c20; border: 1px solid #34343b; border-radius: 10px; } QFrame#SearchResultCard:hover { border: 1px solid #71717a; } QFrame#SearchResultCard[selected=\"true\"] { background: #202b28; border: 1px solid #22a06b; }")
            row = QHBoxLayout(card)
            row.setContentsMargins(12, 10, 12, 10)
            checkbox = QCheckBox()
            checkbox.setProperty("video_id", item["id"])
            checkbox.setFixedSize(30, 34)
            checkbox.setStyleSheet("QCheckBox { spacing: 0; } QCheckBox::indicator { width: 22px; height: 22px; } QCheckBox::indicator:unchecked { background: #27272a; border: 2px solid #a1a1aa; border-radius: 5px; } QCheckBox::indicator:checked { background: #16a34a; border: 2px solid #4ade80; border-radius: 5px; }")
            thumbnail = QLabel()
            thumbnail.setFixedSize(160, 90)
            thumbnail.setScaledContents(True)
            thumbnail.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            try:
                image = requests.get(item.get("thumbnail", ""), timeout=10, headers={"User-Agent": "Mozilla/5.0"})
                image.raise_for_status()
                pixmap = QPixmap()
                pixmap.loadFromData(image.content)
                if not pixmap.isNull(): thumbnail.setPixmap(pixmap)
            except requests.RequestException:
                thumbnail.setPixmap(build_default_thumbnail(item.get("title", ""), 160, 90))
            text = QVBoxLayout()
            title = QLabel(item.get("title", "Sem título")); title.setWordWrap(True)
            title.setStyleSheet("font-size: 13px; font-weight: 600; color: #fafafa;")
            channel = QLabel(f"{item.get('channel', 'Canal desconhecido')} · {self.format_duration(item.get('duration'))}")
            channel.setStyleSheet("color: #a1a1aa;")
            url_label = QLabel("YouTube · será consultado no Chordify ao adicionar")
            url_label.setStyleSheet("color: #71717a; font-size: 10px;")
            text.addWidget(title); text.addWidget(channel); text.addStretch(); text.addWidget(url_label)
            row.addWidget(checkbox); row.addWidget(thumbnail); row.addLayout(text, 1)
            checkbox.stateChanged.connect(lambda _state, c=card, cb=checkbox: c.setProperty("selected", cb.isChecked()))
            checkbox.toggled.connect(self.update_selection_ui)
            def toggle_card(event, cb=checkbox, selected_card=card):
                if event.button() == Qt.MouseButton.LeftButton:
                    cb.setChecked(not cb.isChecked())
                    selected_card.setProperty("selected", cb.isChecked())
                    selected_card.style().unpolish(selected_card); selected_card.style().polish(selected_card)
            card.mousePressEvent = toggle_card
            self.cards.addWidget(card)
        self.download_button.setEnabled(False)
        self.download_mp3_switch.hide()
        self.status_label.setText(f"{len(items)} resultados encontrados. Clique na linha ou na caixa para selecionar.")

    def update_selection_ui(self, *_: object) -> None:
        has_selection = bool(self.selected_items())
        self.download_mp3_switch.setVisible(has_selection)
        self.download_button.setEnabled(has_selection)

    @staticmethod
    def format_duration(seconds: Any) -> str:
        if not isinstance(seconds, (int, float)):
            return "duração desconhecida"
        return f"{int(seconds) // 60}:{int(seconds) % 60:02d}"

    def selected_items(self) -> list[dict[str, Any]]:
        selected_ids = set()
        for index in range(self.cards.count()):
            checkbox = self.cards.itemAt(index).widget().findChild(QCheckBox)
            if checkbox and checkbox.isChecked():
                selected_ids.add(checkbox.property("video_id"))
        return [item for item in self.results if item["id"] in selected_ids]

    def download_selected(self) -> None:
        selected = self.selected_items()
        if not selected:
            self.status_label.setText("Selecione pelo menos uma música.")
            return
        try:
            items = normalize_download_items(selected)
        except ValueError as exc:
            self.status_label.setText(str(exc))
            return
        self.download_button.setEnabled(False)
        wants_mp3 = self.download_mp3_switch.isChecked()
        self.status_label.setText("Processando YouTube e consultando Chordify..." + (" O MP3 também será baixado." if wants_mp3 else " Sem baixar MP3."))
        self.download_thread = QThread()
        self.download_worker = DownloadWorker(items, download_mp3=wants_mp3)
        self.download_worker.moveToThread(self.download_thread)
        self.download_thread.started.connect(self.download_worker.run)
        self.download_worker.progress.connect(self.download_progress)
        self.download_worker.finished.connect(self.download_finished)
        self.download_worker.failed.connect(self.download_failed)
        self.download_worker.finished.connect(self.finish_download)
        self.download_worker.failed.connect(self.finish_download)
        self.download_thread.start()

    def download_progress(self, status: dict[str, Any]) -> None:
        self.status_label.setText(
            f"{status['status']} — {status.get('completed', 0)}/{status.get('total', 0)}"
        )

    def finish_download(self, *_: object) -> None:
        self.download_button.setEnabled(True)
        if self.download_thread:
            self.download_thread.quit()
            self.download_thread.wait()
            self.download_thread = None
            self.download_worker = None

    def download_failed(self, message: str) -> None:
        self.status_label.setText(f"Falha: {message}")

    def download_finished(self, result: dict[str, Any]) -> None:
        items = result.get("items") or []
        added = 0
        chordify_ok = 0
        errors = []
        audio_errors = []
        for item in items:
            song_id = self.database.create_youtube_song(item, item.get("audio_path"))
            chordify = item.get("chordify")
            if chordify is not None:
                self.database.update_chordify_metadata(song_id, chordify.get("bpm"), chordify.get("musical_key") or "")
                if chordify.get("chords"):
                    self.database.replace_chords(song_id, chordify["chords"])
                chordify_ok += 1
            elif item.get("chordify_error"):
                errors.append(f"{item.get('title')}: {item['chordify_error']}")
            if item.get("audio_error"):
                audio_errors.append(f"{item.get('title')}: {item['audio_error']}")
            added += 1
        self.database.scan_downloads()
        summary = f"{added} música(s) adicionada(s); Chordify: {chordify_ok}/{added}."
        if result.get("download_mp3"):
            summary += " MP3 solicitado."
        if errors:
            summary += " Algumas consultas ao Chordify falharam; veja os detalhes ao editar a música/marcadores."
        if audio_errors:
            summary += " Houve falha no MP3 de uma ou mais músicas; os dados do YouTube/Chordify foram mantidos."
        self.status_label.setText(summary)
        self.song_downloaded.emit()


class WaveformWidget(QWidget):
    position_clicked = Signal(int)
    marker_moved = Signal(int, int)

    def __init__(self) -> None:
        super().__init__()
        self.duration_ms = 1
        self.position_ms = 0
        self.markers: list[tuple[str, int]] = []
        self.dragged_marker = -1
        self.setMinimumHeight(130)

    def set_track(self, duration_ms: int, markers: list[tuple[str, int]]) -> None:
        self.duration_ms = max(duration_ms, 1)
        self.markers = markers
        self.update()

    def set_position(self, position_ms: int) -> None:
        self.position_ms = position_ms
        self.update()

    def mousePressEvent(self, event) -> None:
        if self.width() > 0:
            position_ms = int(event.position().x() / self.width() * self.duration_ms)
            distances = [
                abs(position_ms - marker_position) for _, marker_position in self.markers
            ]
            if distances and min(distances) <= max(self.duration_ms // max(self.width(), 1) * 12, 500):
                self.dragged_marker = distances.index(min(distances))
            else:
                self.position_clicked.emit(position_ms)

    def mouseMoveEvent(self, event) -> None:
        if self.dragged_marker < 0 or self.width() <= 0:
            return
        position_ms = max(0, min(self.duration_ms, int(event.position().x() / self.width() * self.duration_ms)))
        name, _ = self.markers[self.dragged_marker]
        self.markers[self.dragged_marker] = (name, position_ms)
        self.marker_moved.emit(self.dragged_marker, position_ms)
        self.update()

    def mouseReleaseEvent(self, event) -> None:
        self.dragged_marker = -1

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#111827"))
        center = self.height() / 2
        painter.setPen(QPen(QColor("#475569"), 2))
        points = []
        for x in range(0, self.width(), 5):
            amplitude = 12 + ((x * 37) % 37)
            points.append(QPointF(x, center - amplitude))
            points.append(QPointF(x, center + amplitude))
        for point in points:
            painter.drawLine(QPointF(point.x(), center), point)
        for name, start_ms in self.markers:
            x = start_ms / self.duration_ms * self.width()
            painter.setPen(QPen(QColor(section_color(name)), 2))
            painter.drawLine(QPointF(x, 0), QPointF(x, self.height()))
        position_x = self.position_ms / self.duration_ms * self.width()
        painter.setPen(QPen(QColor("#facc15"), 3))
        painter.drawLine(QPointF(position_x, 0), QPointF(position_x, self.height()))


class MarkerDialog(QDialog):
    def __init__(self, parent: QWidget, position_ms: int) -> None:
        super().__init__(parent)
        self.setWindowTitle("Adicionar seção")
        self.name = QTextEdit()
        self.name.setPlaceholderText("Ex.: Intro, Verso 1, Pré-refrão, Refrão")
        self.name.setFixedHeight(55)
        self.position = QLabel(f"{position_ms / 1000:.2f}s")
        layout = QFormLayout(self)
        layout.addRow("Nome da seção:", self.name)
        layout.addRow("Início:", self.position)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


class SectionCard(QFrame):
    double_clicked = Signal(int)

    def __init__(self, start_ms: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.start_ms = start_ms
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def mouseDoubleClickEvent(self, event) -> None:
        self.double_clicked.emit(self.start_ms)
        super().mouseDoubleClickEvent(event)


class ResponsiveTabWidget(QTabWidget):
    def minimumSizeHint(self) -> QSize:
        return QSize(0, 0)


class CountdownOverlay(QWidget):
    finished = Signal()

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.counter = 1
        self.timer = QTimer(self)
        self.timer.setInterval(800)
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

    def set_interval(self, interval_ms: int) -> None:
        self.timer.setInterval(interval_ms)

    def start(self) -> None:
        self.counter = 1
        self.label.setText("1")
        self.show()
        self.raise_()
        self.label.setGeometry(
            max(0, (self.width() - 320) // 2),
            max(0, (self.height() - 240) // 2),
            min(320, self.width()),
            min(240, self.height()),
        )
        self.timer.start()

    def advance(self) -> None:
        if self.counter >= 4:
            self.timer.stop()
            self.hide()
            self.finished.emit()
            return
        self.counter += 1
        self.label.setText(str(self.counter))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.label.setGeometry(
            max(0, (self.width() - 320) // 2),
            max(0, (self.height() - 240) // 2),
            min(320, self.width()),
            min(240, self.height()),
        )


class SongFormDialog(QDialog):
    """Modal para criar ou editar música (nome, artista, BPM, tom e thumbnail opcional)."""

    def __init__(
        self,
        parent: QWidget,
        title_text: str = "Criar música",
        initial: sqlite3.Row | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(title_text)
        self.setMinimumWidth(420)
        self.go_to_markers = False
        self.thumbnail_path = (initial["thumbnail"] if initial and initial["thumbnail"] else "")

        self.name_input = QLineEdit(initial["title"] if initial else "")
        self.name_input.setPlaceholderText("Nome da música")
        self.artist_input = QLineEdit(initial["artist"] if initial and initial["artist"] else "")
        self.artist_input.setPlaceholderText("Artista")
        self.bpm_input = QLineEdit(
            str(int(initial["bpm"])) if initial and initial["bpm"] is not None else ""
        )
        self.bpm_input.setPlaceholderText("Ex.: 120")
        self.original_key_input = QLineEdit(
            initial["original_key"] if initial and initial["original_key"] else ""
        )
        self.original_key_input.setPlaceholderText("Ex.: E, Bm, G")
        self.custom_key_input = QLineEdit(
            initial["musical_key"] if initial and initial["musical_key"] else ""
        )
        self.custom_key_input.setPlaceholderText("Opcional (padrão igual ao original)")

        self.preview_label = QLabel()
        self.preview_label.setFixedSize(280, 158)
        self.preview_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_label.setStyleSheet("border: 1px solid #3f3f46; border-radius: 8px;")
        self.choose_thumb_button = QPushButton("Escolher thumbnail...")
        self.choose_thumb_button.clicked.connect(self.choose_thumbnail)
        self.clear_thumb_button = QPushButton("Usar padrão")
        self.clear_thumb_button.clicked.connect(self.clear_thumbnail)
        self.name_input.textChanged.connect(self.update_preview)

        form = QFormLayout()
        form.addRow("Nome:", self.name_input)
        form.addRow("Artista:", self.artist_input)
        form.addRow("BPM:", self.bpm_input)
        form.addRow("Tom original:", self.original_key_input)
        if initial is not None:
            form.addRow("Tom customizado:", self.custom_key_input)

        thumb_buttons = QHBoxLayout()
        thumb_buttons.addWidget(self.choose_thumb_button)
        thumb_buttons.addWidget(self.clear_thumb_button)
        thumb_buttons.addStretch()

        actions = QHBoxLayout()
        cancel_btn = QPushButton("Cancelar")
        cancel_btn.clicked.connect(self.reject)
        save_btn = QPushButton("Salvar")
        save_btn.clicked.connect(self.accept_save)
        markers_btn = QPushButton("Salvar e ir para marcações")
        markers_btn.setStyleSheet(
            "background-color: #10b981; color: #09090b; font-weight: bold; padding: 6px 12px; border-radius: 6px;"
        )
        markers_btn.clicked.connect(self.accept_and_markers)
        actions.addStretch()
        actions.addWidget(cancel_btn)
        actions.addWidget(save_btn)
        actions.addWidget(markers_btn)

        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(QLabel("Thumbnail (opcional):"))
        layout.addWidget(self.preview_label, alignment=Qt.AlignmentFlag.AlignCenter)
        layout.addLayout(thumb_buttons)
        layout.addSpacing(8)
        layout.addLayout(actions)
        self.update_preview()

    def update_preview(self) -> None:
        self.preview_label.setPixmap(
            song_thumbnail_pixmap(self.name_input.text() or "NOVA MÚSICA", self.thumbnail_path, 280, 158)
        )

    def choose_thumbnail(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Selecionar thumbnail", "", "Imagens (*.png *.jpg *.jpeg *.webp)"
        )
        if path:
            self.thumbnail_path = path
            self.update_preview()

    def clear_thumbnail(self) -> None:
        self.thumbnail_path = ""
        self.update_preview()

    def accept_save(self) -> None:
        if not self.name_input.text().strip():
            QMessageBox.warning(self, "Campo obrigatório", "Informe o nome da música.")
            return
        self.go_to_markers = False
        self.accept()

    def accept_and_markers(self) -> None:
        if not self.name_input.text().strip():
            QMessageBox.warning(self, "Campo obrigatório", "Informe o nome da música.")
            return
        self.go_to_markers = True
        self.accept()

    def values(self) -> dict[str, Any]:
        bpm_text = self.bpm_input.text().strip().replace(",", ".")
        bpm_val = float(bpm_text) if bpm_text else None
        orig_key = self.original_key_input.text().strip() or None
        custom_key = self.custom_key_input.text().strip() or orig_key
        return {
            "title": self.name_input.text().strip(),
            "artist": self.artist_input.text().strip(),
            "bpm": bpm_val,
            "original_key": orig_key,
            "custom_key": custom_key,
            "thumbnail": self.thumbnail_path or None,
        }


class SongLibraryCard(QFrame):
    edit_requested = Signal(int)
    markers_requested = Signal(int)
    open_folder_requested = Signal(int)
    copy_path_requested = Signal(int)
    copy_youtube_url_requested = Signal(int)
    reprocess_requested = Signal(int)
    selection_changed = Signal(int, bool)  # <--- ADICIONADO (para seleção em lote)
    delete_requested = Signal(int)

    def __init__(self, row: sqlite3.Row, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.song_id = int(row["id"])
        self.is_selected = False  # <--- ADICIONADO
        self.setFixedWidth(280)
        self.setStyleSheet(
            """
            QFrame#SongLibraryCard {
                background-color: #18181b;
                border: 2px solid #27272a;
                border-radius: 10px;
            }
            QFrame#SongLibraryCard:hover {
                border: 2px solid #52525b;
            }
            QFrame#SongLibraryCard[selected="true"] {
                border: 2px solid #10b981;
                background-color: #14231f;
            }
            """
        )
        self.setObjectName("SongLibraryCard")
        
        # <--- ADICIONADO: Checkbox de seleção
        self.checkbox = QCheckBox()
        self.checkbox.setFixedSize(24, 24)
        self.checkbox.setStyleSheet(
            "QCheckBox { spacing: 0; } QCheckBox::indicator { width: 20px; height: 20px; } "
            "QCheckBox::indicator:unchecked { background: #27272a; border: 2px solid #a1a1aa; border-radius: 4px; } "
            "QCheckBox::indicator:checked { background: #10b981; border: 2px solid #34d399; border-radius: 4px; }"
        )
        self.checkbox.toggled.connect(self._on_checked)

        thumb_label = QLabel()
        thumb_label.setFixedSize(260, 146)
        thumb_label.setPixmap(
            song_thumbnail_pixmap(row["title"], row["thumbnail"], 260, 146)
        )
        thumb_label.setStyleSheet("border-radius: 6px;")

        title_label = QLabel(row["title"])
        title_label.setStyleSheet("font-weight: bold; font-size: 13px; color: #fafafa;")
        title_label.setWordWrap(True)

        artist_label = QLabel(row["artist"] or "Artista não definido")
        artist_label.setStyleSheet("color: #a1a1aa; font-size: 11px;")

        bpm_text = f"{int(row['bpm'])}" if row["bpm"] is not None else "—"
        orig_key = row["original_key"] or "—"
        custom_key = row["musical_key"] or orig_key
        meta_label = QLabel(f"BPM: {bpm_text} • Tom: {orig_key} / {custom_key}")
        meta_label.setStyleSheet("color: #d4d4d8; font-size: 11px;")

        source = (row["source"] if "source" in row.keys() and row["source"] else "youtube").lower()
        is_created = source == "created" or str(row["file_path"] or "").startswith("created://")
        badge = QLabel("Criado" if is_created else "YouTube")
        badge.setStyleSheet(
            f"background-color: {'#0e7490' if is_created else '#991b1b'}; "
            "color: #fafafa; font-size: 10px; font-weight: bold; padding: 2px 8px; border-radius: 9px;"
        )

        menu_button = QPushButton("•••")
        menu_button.setFixedSize(32, 24)
        menu_button.setStyleSheet(
            "QPushButton { background: transparent; color: #d4d4d8; border: none; font-weight: bold; }"
            "QPushButton:hover { background: #27272a; border-radius: 4px; }"
        )
        menu = QMenu(menu_button)
        menu.addAction("Editar música", lambda: self.edit_requested.emit(self.song_id))
        menu.addAction("Adicionar marcações", lambda: self.markers_requested.emit(self.song_id))
        menu.addAction("Ir para pasta do mp3", lambda: self.open_folder_requested.emit(self.song_id))
        menu.addAction("Copiar path mp3", lambda: self.copy_path_requested.emit(self.song_id))
        menu.addAction("Copiar URL do YouTube", lambda: self.copy_youtube_url_requested.emit(self.song_id))  # <--- ADICIONADO
        menu.addAction("Reprocessar metadados", lambda: self.reprocess_requested.emit(self.song_id))  # <--- ADICIONADO
        menu.addSeparator()
        menu.addAction("Excluir", lambda: self.delete_requested.emit(self.song_id))
        menu_button.setMenu(menu)

        footer = QHBoxLayout()
        footer.addWidget(self.checkbox)  # <--- ADICIONADO
        footer.addWidget(badge)
        footer.addStretch()
        footer.addWidget(menu_button)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(6)
        layout.addWidget(thumb_label)
        layout.addWidget(title_label)
        layout.addWidget(artist_label)
        layout.addWidget(meta_label)
        layout.addLayout(footer)

    def mouseDoubleClickEvent(self, event) -> None:
        self.markers_requested.emit(self.song_id)
        super().mouseDoubleClickEvent(event)

    def _on_checked(self, checked: bool) -> None:
        self.is_selected = checked
        self.setProperty("selected", checked)
        self.style().unpolish(self)
        self.style().polish(self)
        self.selection_changed.emit(self.song_id, checked)

    def mousePressEvent(self, event) -> None:
        # Permite clicar no card para selecionar, exceto se clicar em botões
        if event.button() == Qt.MouseButton.LeftButton:
            child = self.childAt(event.pos())
            if not child or not isinstance(child, (QPushButton, QCheckBox)):
                self.checkbox.setChecked(not self.checkbox.isChecked())
        super().mousePressEvent(event)


class LibraryPage(QWidget):
    song_selected = Signal(int)
    sync_requested = Signal()
    songs_removed = Signal(list)
    navigate_to_editor = Signal(int)  # <--- ADICIONADO

    def __init__(self, database: Database) -> None:
        super().__init__()
        self.database = database
        self.model = SongModel(database)
        self.table = QTableView()
        self.table.setModel(self.model)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        header = self.table.horizontalHeader()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setMinimumSectionSize(80)
        widths = loops.load_setting("library_column_widths")
        if not (isinstance(widths, list) and len(widths) == self.model.columnCount()):
            widths = [280, 180, 110, 130, 420]
        for column, width in enumerate(widths):
            self.table.setColumnWidth(column, int(width))
        self.widths_timer = QTimer(self)
        self.widths_timer.setSingleShot(True)
        self.widths_timer.setInterval(300)
        self.widths_timer.timeout.connect(self.save_column_widths)
        header.sectionResized.connect(lambda *_: self.widths_timer.start())
        QGuiApplication.instance().aboutToQuit.connect(self.save_column_widths)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.ActionsContextMenu)
        folder_action = QAction("Abrir Pasta", self.table)
        folder_action.triggered.connect(self.open_folder)
        self.table.addAction(folder_action)
        self.folder_button = QPushButton("Abrir Pasta")
        self.folder_button.clicked.connect(self.open_folder)
        self.folder_button.setEnabled(False)
        self.table.doubleClicked.connect(lambda index: self.song_selected.emit(self.model.rows[index.row()]["id"]))
        self.table.selectionModel().selectionChanged.connect(self.update_remove_button)
        self.import_button = QPushButton("Importar MP3")
        self.import_button.clicked.connect(self.import_mp3)
        self.redownload_button = QPushButton("Baixar novamente")
        self.redownload_button.clicked.connect(self.redownload_selected)
        self.redownload_button.setEnabled(False)
        self.status_label = QLabel()
        self.status_label.setWordWrap(True)
        self.refresh_button = QPushButton("Atualizar")
        self.refresh_button.clicked.connect(self.reload)
        self.create_button = QPushButton("+ Criar música")
        self.create_button.setStyleSheet(
            "background-color: #10b981; color: #09090b; font-weight: bold; padding: 6px 12px; border-radius: 6px;"
        )
        self.create_button.clicked.connect(self.create_song)

        # <--- ADICIONADOS: Botões de seleção em lote
        self.select_all_button = QPushButton("Marcar todos")
        self.select_all_button.clicked.connect(self.select_all_cards)
        
        self.remove_selected_button = QPushButton("Remover selecionados")
        self.remove_selected_button.setStyleSheet(
            "background-color: #dc2626; color: white; font-weight: bold; padding: 6px 12px; border-radius: 6px;"
        )
        self.remove_selected_button.clicked.connect(self.remove_selected_songs)
        self.remove_selected_button.setEnabled(False)
        
        self.selected_song_ids = set()  # <--- ADICIONADO

        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Buscar na biblioteca...")
        self.search_input.textChanged.connect(self.render_cards)
        self.sync_button = QPushButton("Sincronizar tablet")
        self.sync_button.clicked.connect(self.sync_requested.emit)
        buttons = QHBoxLayout()
        buttons.addWidget(self.create_button)
        buttons.addWidget(self.import_button)
        buttons.addWidget(self.select_all_button)      # <--- ADICIONADO
        buttons.addWidget(self.remove_selected_button) # <--- ADICIONADO
        buttons.addWidget(self.refresh_button)
        buttons.addWidget(self.sync_button)
        buttons.addStretch()
        buttons.addWidget(self.search_input)

        self.cards_container = QWidget()
        self.cards_grid = QGridLayout(self.cards_container)
        self.cards_grid.setSpacing(12)
        self.cards_grid.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.cards_scroll = QScrollArea()
        self.cards_scroll.setWidgetResizable(True)
        self.cards_scroll.setWidget(self.cards_container)

        layout = QVBoxLayout(self)
        layout.addLayout(buttons)
        layout.addWidget(self.status_label)
        layout.addWidget(QLabel("Biblioteca — cards de música (dê duplo clique ou use ••• para ações)"))
        layout.addWidget(self.cards_scroll)
        self.render_cards()

    def create_song(self) -> None:
        dialog = SongFormDialog(self, "Criar música")
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        values = dialog.values()
        song_id = self.database.create_song(
            title=values["title"],
            artist=values["artist"],
            bpm=values["bpm"],
            musical_key=values["original_key"],
            thumbnail=values["thumbnail"],
        )
        self.reload()
        if dialog.go_to_markers:
            self.song_selected.emit(song_id)

    def edit_song_card(self, song_id: int) -> None:
        row = self.database.song(song_id)
        if not row:
            return
        dialog = SongFormDialog(self, "Editar música", initial=row)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        values = dialog.values()
        self.database.update_song_details(
            song_id=song_id,
            title=values["title"],
            artist=values["artist"],
            bpm=values["bpm"],
            original_key=values["original_key"],
            custom_key=values["custom_key"],
            thumbnail=values["thumbnail"],
        )
        self.reload()
        if dialog.go_to_markers:
            self.song_selected.emit(song_id)

    def open_song_folder_by_id(self, song_id: int) -> None:
        song = self.database.song(song_id)
        if not song or str(song["file_path"]).startswith("created://"):
            QMessageBox.information(self, "Ir para pasta do mp3", "Esta música foi criada manualmente e ainda não possui MP3.")
            return
        warning = loops.open_song_folder(song["file_path"])
        if warning:
            QMessageBox.warning(self, "Ir para pasta do mp3", warning)

    def copy_song_path_by_id(self, song_id: int) -> None:
        song = self.database.song(song_id)
        if not song or str(song["file_path"]).startswith("created://"):
            QMessageBox.information(self, "Copiar path mp3", "Esta música não possui arquivo MP3 vinculado.")
            return
        QGuiApplication.clipboard().setText(str(song["file_path"]))
        self.status_label.setText(f"Caminho copiado: {song['file_path']}")

    def copy_youtube_url_by_id(self, song_id: int) -> None:
        print(f"[DEBUG] Tentando copiar URL para song_id: {song_id}")
        song = self.database.song(song_id)
        if not song:
            QMessageBox.information(self, "Copiar URL", "Música não encontrada.")
            return
        
        # Acesso seguro via colchetes, com fallback para string vazia se a coluna não existir
        url = song["youtube_url"] if "youtube_url" in song.keys() and song["youtube_url"] else ""
        
        if not url:
            print("[DEBUG] Erro: Campo youtube_url está vazio ou inexistente.")
            QMessageBox.information(
                self, 
                "Copiar URL", 
                "Esta música não possui URL do YouTube salva.\n\nDica: Baixe-a pela aba 'Buscar e baixar' para vincular a URL automaticamente."
            )
            return
        
        QGuiApplication.clipboard().setText(str(url))
        self.status_label.setText(f"URL do YouTube copiada: {url}")
        print(f"[DEBUG] Sucesso! URL copiada: {url}")
        QMessageBox.information(self, "Sucesso", f"URL copiada para a área de transferência:\n\n{url}")

    def delete_song_by_id(self, song_id: int) -> None:
        song = self.database.song(song_id)
        if not song:
            return
        answer = QMessageBox.question(
            self,
            "Excluir música",
            f"Deseja excluir '{song['title']}' da biblioteca?",
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.database.delete_songs([song_id])
            self.songs_removed.emit([song_id])
            self.reload()

    def reprocess_song(self, song_id: int) -> None:
        song = self.database.song(song_id)
        if not song:
            return
        
        video_id = (song["youtube_id"] or "").strip()
        if not video_id:
            QMessageBox.warning(
                self,
                "Reprocessar",
                "Esta música não possui um ID do YouTube vinculado. "
                "O reprocessamento só está disponível para músicas vinculadas ao YouTube.",
            )
            return
        
        answer = QMessageBox.question(
            self,
            "Reprocessar música",
            f"Deseja reprocessar os metadados (capa, nome, artista, BPM, tom, cifras) de:\n'{song['title']}'?\n\n"
            "As seções (marcações) existentes serão mantidas.\n\n"
            "Deseja também baixar o arquivo MP3 novamente?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.No,
        )
        
        if answer == QMessageBox.StandardButton.Cancel:
            return
            
        download_mp3 = (answer == QMessageBox.StandardButton.Yes)
        
        self.status_label.setText(f"Reprocessando: {song['title']}...")
        
        self.reprocess_thread = QThread(self)
        self.reprocess_worker = DownloadWorker(
            [
                {
                    "video_id": video_id,
                    "title": song["title"],
                    "channel": song["artist"] or "",
                    "duration": (song["duration_ms"] or 0) / 1000,
                    "thumbnail": song["thumbnail"] or "",
                }
            ],
            download_mp3=download_mp3
        )
        self.reprocess_worker.moveToThread(self.reprocess_thread)
        self.reprocess_thread.started.connect(self.reprocess_worker.run)
        self.reprocess_worker.progress.connect(
            lambda status: self.status_label.setText(f"Reprocessando: {status.get('status', 'processando')}...")
        )
        self.reprocess_worker.failed.connect(self.reprocess_failed)
        self.reprocess_worker.finished.connect(self.reprocess_finished)
        self.reprocess_worker.finished.connect(self.reprocess_thread.quit)
        self.reprocess_worker.failed.connect(self.reprocess_thread.quit)
        self.reprocess_thread.finished.connect(self.reprocess_thread.deleteLater)
        self.reprocess_thread.start()

    def reprocess_failed(self, message: str) -> None:
        self.status_label.setText(f"Falha ao reprocessar: {message}")
        QMessageBox.warning(self, "Reprocessar", f"Falha ao reprocessar: {message}")

    def reprocess_finished(self, result: dict[str, Any]) -> None:
        items = result.get("items") or []
        if not items:
            self.status_label.setText("Reprocessamento concluído sem alterações.")
            return
            
        item = items[0]
        # create_youtube_song atualiza título, artista, URL, thumbnail e caminho do áudio, 
        # mas PRESERVA as seções existentes no banco de dados.
        song_id = self.database.create_youtube_song(item, item.get("audio_path"))
        
        chordify = item.get("chordify")
        if chordify is not None:
            self.database.update_chordify_metadata(song_id, chordify.get("bpm"), chordify.get("musical_key") or "")
            if chordify.get("chords"):
                self.database.replace_chords(song_id, chordify["chords"])
                
        self.database.scan_downloads()
        self.reload()
        
        msg = "Metadados atualizados com sucesso. As seções foram mantidas."
        if result.get("download_mp3"):
            if item.get("audio_path"):
                msg += " MP3 baixado e vinculado."
            else:
                msg += " Falha ao baixar o MP3, mas os metadados foram atualizados."
                
        self.status_label.setText(msg)
        QMessageBox.information(self, "Reprocessar", msg)

    def render_cards(self) -> None:
        while self.cards_grid.count():
            item = self.cards_grid.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

        # Limpa seleções ao filtrar/buscar
        self.selected_song_ids.clear()
        self.remove_selected_button.setEnabled(False)

        query = self.search_input.text().strip().casefold()
        rows = [
            row
            for row in self.model.rows
            if not query
            or query in (row["title"] or "").casefold()
            or query in (row["artist"] or "").casefold()
        ]
        columns = 3
        for idx, row in enumerate(rows):
            card = SongLibraryCard(row, self.cards_container)
            card.edit_requested.connect(self.edit_song_card)
            card.markers_requested.connect(lambda sid: self.navigate_to_editor.emit(sid))
            card.open_folder_requested.connect(self.open_song_folder_by_id)
            card.copy_path_requested.connect(self.copy_song_path_by_id)
            card.copy_youtube_url_requested.connect(self.copy_youtube_url_by_id)
            card.reprocess_requested.connect(self.reprocess_song)  # <--- ADICIONADO
            card.delete_requested.connect(self.delete_song_by_id)
            card.selection_changed.connect(self._on_card_selection_changed)  # <--- ADICIONADO
            self.cards_grid.addWidget(card, idx // columns, idx % columns)

    def reload(self) -> None:
        self.model.reload()
        self.render_cards()
        self.update_remove_button()

    def selected_song_ids(self) -> list[int]:
        rows = sorted({index.row() for index in self.table.selectionModel().selectedRows()})
        return [
            int(self.model.rows[row]["id"])
            for row in rows
            if 0 <= row < len(self.model.rows)
        ]

    def update_remove_button(self, *_: object) -> None:
        selected = self.selected_song_ids()
        self.redownload_button.setEnabled(len(selected) == 1)
        self.folder_button.setEnabled(len(selected) == 1)

    def save_column_widths(self) -> None:
        loops.save_setting(
            "library_column_widths",
            [self.table.columnWidth(column) for column in range(self.model.columnCount())],
        )

    def _on_card_selection_changed(self, song_id: int, is_selected: bool) -> None:
        if is_selected:
            self.selected_song_ids.add(song_id)
        else:
            self.selected_song_ids.discard(song_id)
        self.remove_selected_button.setEnabled(len(self.selected_song_ids) > 0)

    def select_all_cards(self) -> None:
        # Verifica se todos os cards visíveis já estão selecionados
        all_selected = True
        for i in range(self.cards_grid.count()):
            widget = self.cards_grid.itemAt(i).widget()
            if isinstance(widget, SongLibraryCard):
                if not widget.checkbox.isChecked():
                    all_selected = False
                    break

        # Inverte a seleção
        for i in range(self.cards_grid.count()):
            widget = self.cards_grid.itemAt(i).widget()
            if isinstance(widget, SongLibraryCard):
                widget.checkbox.setChecked(not all_selected)

    def remove_selected_songs(self) -> None:
        if not self.selected_song_ids:
            return

        count = len(self.selected_song_ids)
        answer = QMessageBox.question(
            self,
            "Remover músicas",
            f"Tem certeza que deseja remover {count} música(s) selecionada(s)?\n\n"
            "⚠️ Isso apagará os arquivos MP3 do computador e removerá os dados do banco de dados.\n"
            "Esta ação não pode ser desfeita.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )

        if answer != QMessageBox.StandardButton.Yes:
            return

        ids_to_delete = list(self.selected_song_ids)
        deleted_count = 0
        failed_files = []

        for song_id in ids_to_delete:
            song = self.database.song(song_id)
            if not song:
                continue

            file_path = str(song["file_path"] or "")
            
            # 1. Deleta o arquivo do disco (se não for um link virtual)
            if file_path and not file_path.startswith(("youtube://", "created://")):
                try:
                    path = Path(file_path)
                    if path.exists():
                        path.unlink()
                except PermissionError:
                    failed_files.append(f"{song['title']}: Arquivo em uso ou sem permissão.")
                except Exception as e:
                    failed_files.append(f"{song['9title']}: {e}")

            # 2. Deleta do banco de dados (o cascade do SQLite remove seções e eventos associados)
            try:
                self.database.delete_songs([song_id])
                deleted_count += 1
            except Exception as e:
                failed_files.append(f"{song['title']} (Banco): {e}")

        # Limpa o estado
        self.selected_song_ids.clear()
        self.remove_selected_button.setEnabled(False)
        self.songs_removed.emit(ids_to_delete)
        self.reload()

        # Feedback ao usuário
        if failed_files:
            QMessageBox.warning(
                self,
                "Remoção parcial",
                f"{deleted_count} música(s) removida(s) do banco.\n\n"
                "Erros ao apagar alguns arquivos do disco:\n" + "\n".join(failed_files[:5])
            )
        else:
            QMessageBox.information(self, "Sucesso", f"{deleted_count} música(s) removida(s) com sucesso (banco e disco).")

    def open_folder(self) -> None:
        selected = self.selected_song_ids()
        song = self.database.song(selected[0]) if len(selected) == 1 else None
        if not song:
            QMessageBox.information(self, "Abrir Pasta", "Selecione uma música.")
            return
        warning = loops.open_song_folder(song["file_path"])
        if warning:
            QMessageBox.warning(self, "Abrir Pasta", warning)

    def redownload_selected(self) -> None:
        song_ids = self.selected_song_ids()
        if len(song_ids) != 1:
            return
        song = self.database.song(song_ids[0])
        if not song:
            return
        video_id = (song["youtube_id"] or "").strip()
        if not video_id:
            QMessageBox.warning(
                self,
                "Link do YouTube não encontrado",
                "Esta música não possui um link do YouTube salvo. "
                "Use a aba 'Buscar e baixar' para baixá-la novamente.",
            )
            return
        self.redownload_button.setEnabled(False)
        self.status_label.setText(f"Baixando novamente: {song['title']}")
        self.redownload_thread = QThread(self)
        self.redownload_worker = DownloadWorker(
            [
                {
                    "video_id": video_id,
                    "title": song["title"],
                    "channel": song["artist"] or "",
                    "duration": (song["duration_ms"] or 0) / 1000,
                    "thumbnail": song["thumbnail"] or "",
                }
            ]
        )
        self.redownload_worker.moveToThread(self.redownload_thread)
        self.redownload_thread.started.connect(self.redownload_worker.run)
        self.redownload_worker.progress.connect(
            lambda status: self.status_label.setText(
                f"Baixando novamente: {status.get('completed', 0)}/{status.get('total', 0)}"
            )
        )
        self.redownload_worker.failed.connect(self.redownload_failed)
        self.redownload_worker.finished.connect(self.redownload_finished)
        self.redownload_worker.finished.connect(self.redownload_thread.quit)
        self.redownload_worker.failed.connect(self.redownload_thread.quit)
        self.redownload_thread.finished.connect(self.redownload_thread.deleteLater)
        self.redownload_thread.start()

    def redownload_failed(self, message: str) -> None:
        self.redownload_button.setEnabled(True)
        self.status_label.setText(f"Falha ao baixar novamente: {message}")

    def redownload_finished(self, _: dict[str, Any]) -> None:
        imported = self.database.scan_downloads()
        self.reload()
        self.status_label.setText(
            "Download concluído."
            if imported == 0
            else f"Download concluído. {imported} música(s) atualizada(s) na biblioteca."
        )
        self.redownload_button.setEnabled(True)

    def import_mp3(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(self, "Importar músicas", "", "Áudio (*.mp3 *.wav *.m4a *.ogg)")
        for path in paths:
            self.database.import_song(path)
        self.reload()

    def remove_selected(self) -> None:
        QMessageBox.information(
            self,
            "Biblioteca permanente",
            "As músicas baixadas fazem parte da biblioteca permanente e não podem ser removidas.",
        )


def qr_pixmap(text: str, size: int = 280) -> QPixmap | None:
    if qrcode is None:
        return None
    code = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=1, border=3)
    code.add_data(text)
    code.make(fit=True)
    matrix = code.get_matrix()
    modules = max(1, len(matrix))
    scale = max(1, size // modules)
    pixmap = QPixmap(modules * scale, modules * scale)
    pixmap.fill(QColor("#ffffff"))
    painter = QPainter(pixmap)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("#0f172a"))
    for y, row in enumerate(matrix):
        for x, dark in enumerate(row):
            if dark:
                painter.drawRect(x * scale, y * scale, scale, scale)
    painter.end()
    return pixmap


class SyncDialog(QDialog):
    def __init__(self, server: SyncServer, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.server = server
        self.setWindowTitle("Sincronizar tablet")
        self.setMinimumWidth(440)
        self.qr_label = QLabel()
        self.qr_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.url_input = QLineEdit(server.url)
        self.url_input.setReadOnly(True)
        self.token_input = QLineEdit(server.token)
        self.token_input.setReadOnly(True)
        self.info_label = QLabel()
        self.info_label.setWordWrap(True)
        copy_url = QPushButton("Copiar URL")
        copy_url.clicked.connect(lambda: QApplication.clipboard().setText(self.url_input.text()))
        copy_token = QPushButton("Copiar token")
        copy_token.clicked.connect(lambda: QApplication.clipboard().setText(self.token_input.text()))
        renew = QPushButton("Novo token")
        renew.clicked.connect(self.renew_token)
        token_row = QHBoxLayout()
        token_row.addWidget(copy_url)
        token_row.addWidget(copy_token)
        token_row.addWidget(renew)
        form = QFormLayout()
        form.addRow("URL do desktop", self.url_input)
        form.addRow("Token", self.token_input)
        layout = QVBoxLayout(self)
        layout.addWidget(self.qr_label)
        layout.addWidget(
            QLabel(
                "No tablet, abra Sincronizar com desktop e escaneie o código.\n"
                "Mantenha o desktop e o tablet na mesma rede Wi-Fi."
            )
        )
        layout.addLayout(form)
        layout.addLayout(token_row)
        layout.addWidget(self.info_label)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.refresh()

    def refresh(self) -> None:
        payload = self.server.pairing_payload()
        pixmap = qr_pixmap(payload)
        if pixmap is None:
            self.qr_label.setText("Instale a dependência 'qrcode' para exibir o QR.")
        else:
            self.qr_label.setPixmap(pixmap)
        self.info_label.setText(
            f"Servidor ativo na porta {self.server.port}. "
            "Se o tablet não conectar, confira o firewall do Windows e o IP exibido."
        )

    def renew_token(self) -> None:
        self.server.regenerate_token()
        self.token_input.setText(self.server.token)
        self.refresh()


class SyncPage(QWidget):
    sync_requested = Signal()

    def __init__(self, database: Database) -> None:
        super().__init__()
        self.database = database
        self.list_widget = QListWidget()
        self.list_widget.itemChanged.connect(self.update_selection)
        self.status_label = QLabel()
        self.status_label.setWordWrap(True)
        self.sync_button = QPushButton("Sincronizar tablet")
        self.sync_button.clicked.connect(self.sync_requested.emit)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Lista de sincronização"))
        layout.addWidget(
            QLabel(
                "Selecione as setlists que devem existir no tablet. "
                "A biblioteca do desktop permanece completa e nunca é apagada."
            )
        )
        layout.addWidget(self.list_widget)
        layout.addWidget(self.status_label)
        layout.addWidget(self.sync_button)
        self.refresh()

    def refresh(self) -> None:
        selected = self.database.synchronized_setlist_ids()
        self.list_widget.blockSignals(True)
        self.list_widget.clear()
        for row in self.database.setlists():
            item = QListWidgetItem(row["name"])
            item.setData(Qt.ItemDataRole.UserRole, row["id"])
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(
                Qt.CheckState.Checked if row["id"] in selected else Qt.CheckState.Unchecked
            )
            self.list_widget.addItem(item)
        self.list_widget.blockSignals(False)
        missing = [
            row["title"]
            for row in self.database.synchronized_songs_missing_audio()
            if not Path(row["file_path"]).is_file()
        ]
        if missing:
            preview = "\n".join(f"• {title}" for title in missing[:6])
            if len(missing) > 6:
                preview += f"\n• ... e mais {len(missing) - 6}"
            self.status_label.setText(
                "Atenção: estas músicas não têm áudio disponível no computador. "
                "Baixe-as novamente ou importe os MP3 antes de sincronizar:\n" + preview
            )
            self.status_label.setStyleSheet("color: #b91c1c;")
        else:
            self.status_label.setText(
                "O tablet receberá somente as setlists marcadas e suas músicas/áudios."
            )
            self.status_label.setStyleSheet("")

    def update_selection(self, item: QListWidgetItem) -> None:
        setlist_id = int(item.data(Qt.ItemDataRole.UserRole))
        self.database.set_setlist_synchronized(
            setlist_id, item.checkState() == Qt.CheckState.Checked
        )


class SongEditorPage(QWidget):
    metadata_saved = Signal(int)

    def __init__(self, database: Database) -> None:
        super().__init__()
        self.database = database
        self.song_id: int | None = None
        self.player = QMediaPlayer()
        self.audio_output = QAudioOutput()
        self.player.setAudioOutput(self.audio_output)
        self.waveform = WaveformWidget()
        self.song_label = QLabel("Nenhuma música selecionada")
        self.play_button = QPushButton("Play")
        self.pause_button = QPushButton("Pause")
        self.stop_button = QPushButton("Stop")
        self.back_button = QPushButton("-5s")
        self.forward_button = QPushButton("+5s")
        self.add_marker_button = QPushButton("Adicionar seção no cursor")
        self.prompt_ai_button = QPushButton("✨ Prompt de Seções (IA)")
        self.prompt_ai_button.setStyleSheet(
            "background-color: #6366f1; color: #ffffff; font-weight: bold; padding: 8px 12px; border-radius: 6px;"
        )
        self.prompt_ai_button.clicked.connect(self.show_ai_prompt_modal)
        self.chordify_button = QPushButton("Buscar BPM, tom e cifras")
        self.chordify_login_button = QPushButton("Abrir login do Chordify")
        self.bpm_input = QLineEdit()
        self.bpm_input.setPlaceholderText("BPM")
        self.bpm_input.setMaximumWidth(120)
        self.key_input = QLineEdit()
        self.key_input.setPlaceholderText("Tom (ex.: G, Bb, F#m)")
        self.key_input.setMaximumWidth(180)
        self.original_key_input = QLineEdit()
        self.original_key_input.setPlaceholderText("Original")
        self.original_key_input.setMaximumWidth(150)
        self.save_metadata_button = QPushButton("Salvar BPM e tom")
        self.export_markers_button = QPushButton("📤 Exportar marcadores")
        self.import_markers_button = QPushButton("📥 Importar marcadores (JSON)")
        self.metadata_label = QLabel("BPM: — | Tom: —")
        self.position = QSlider(Qt.Orientation.Horizontal)
        self.markers = QTableWidget(0, 3)
        self.markers.setHorizontalHeaderLabels(["Seção", "Início", "Ação"])
        controls = QHBoxLayout()
        for button in (self.play_button, self.pause_button, self.stop_button, self.back_button, self.forward_button):
            controls.addWidget(button)
        controls.addWidget(self.position)
        self.play_button.clicked.connect(self.player.play)
        self.pause_button.clicked.connect(self.player.pause)
        self.stop_button.clicked.connect(self.player.stop)
        self.back_button.clicked.connect(lambda: self.player.setPosition(max(0, self.player.position() - 5000)))
        self.forward_button.clicked.connect(lambda: self.player.setPosition(self.player.position() + 5000))
        self.position.sliderMoved.connect(self.player.setPosition)
        self.player.positionChanged.connect(self.on_position_changed)
        self.player.durationChanged.connect(self.on_duration_changed)
        self.space_shortcut = QShortcut(QKeySequence(Qt.Key.Key_Space), self)
        self.space_shortcut.activated.connect(self.toggle_play_pause)
        self.marker_shortcut = QShortcut(QKeySequence(Qt.Key.Key_M), self)
        self.marker_shortcut.activated.connect(self.add_marker)
        self.waveform.position_clicked.connect(self.player.setPosition)
        self.add_marker_button.clicked.connect(self.add_marker)
        self.waveform.marker_moved.connect(self.move_marker)
        self.chordify_button.clicked.connect(self.fetch_chordify_metadata)
        self.chordify_login_button.clicked.connect(self.open_chordify_login_window)
        self.save_metadata_button.clicked.connect(self.save_song_metadata)
        self.export_markers_button.clicked.connect(self.export_markers)
        self.import_markers_button.clicked.connect(self.import_markers)
        layout = QVBoxLayout(self)
        layout.addWidget(self.song_label)
        layout.addWidget(self.waveform)
        layout.addLayout(controls)
        layout.addWidget(self.add_marker_button)
        layout.addWidget(self.prompt_ai_button)
        chordify_controls = QHBoxLayout()
        chordify_controls.addWidget(self.chordify_button)
        chordify_controls.addWidget(self.chordify_login_button)
        chordify_controls.addStretch()
        layout.addLayout(chordify_controls)
        metadata_controls = QHBoxLayout()
        metadata_controls.addWidget(QLabel("BPM:"))
        metadata_controls.addWidget(self.bpm_input)
        metadata_controls.addWidget(QLabel("Tom:"))
        metadata_controls.addWidget(self.key_input)
        metadata_controls.addWidget(QLabel("Tom original:"))
        metadata_controls.addWidget(self.original_key_input)
        metadata_controls.addWidget(self.save_metadata_button)
        metadata_controls.addWidget(self.export_markers_button)
        metadata_controls.addWidget(self.import_markers_button)
        metadata_controls.addStretch()
        layout.addLayout(metadata_controls)
        self.loop_player = QMediaPlayer(self)
        self.loop_output = QAudioOutput(self)
        self.loop_player.setAudioOutput(self.loop_output)
        self.loop_player.setLoops(-1)  # repetição contínua
        self.loop_combo = QComboBox()
        self.loop_combo.setMinimumWidth(220)
        self.loop_combo.activated.connect(self.save_song_loop)
        self.loop_volume = QSlider(Qt.Orientation.Horizontal)
        self.loop_volume.setRange(0, 100)
        self.loop_volume.setMaximumWidth(140)
        self.loop_volume.valueChanged.connect(lambda value: self.loop_output.setVolume(value / 100))
        self.loop_volume.sliderReleased.connect(self.save_song_loop)
        self.loop_volume.actionTriggered.connect(lambda _: QTimer.singleShot(0, self.save_song_loop))
        loop_controls = QHBoxLayout()
        loop_controls.addWidget(QLabel("Loop da música:"))
        loop_controls.addWidget(self.loop_combo, 1)
        for text, slot in (("▶ Loop", self.play_loop), ("■ Loop", self.loop_player.stop),
                           ("Pasta de loops…", self.choose_loops_dir)):
            button = QPushButton(text)
            button.clicked.connect(slot)
            loop_controls.addWidget(button)
        loop_controls.addWidget(QLabel("Volume:"))
        loop_controls.addWidget(self.loop_volume)
        layout.addLayout(loop_controls)
        layout.addWidget(self.metadata_label)
        layout.addWidget(self.markers)

    def load_song(self, song_id: int) -> None:
        song = self.database.song(song_id)
        if not song:
            return
        self.song_id = song_id
        self.refresh_loops()
        has_audio = not str(song["file_path"]).startswith(("youtube://", "created://")) and Path(song["file_path"]).is_file()
        self.song_label.setText(
            f"{song['title']} — {song['file_path']}" if has_audio
            else f"{song['title']} — sem MP3 local (baixe o áudio para usar o player e marcar por reprodução)"
        )
        self.player.setSource(QUrl.fromLocalFile(song["file_path"]) if has_audio else QUrl())
        sections = self.database.sections(song_id)
        self.metadata_label.setText(
            f"BPM: {song['bpm'] or '—'} | Tom: {song['musical_key'] or '—'} | "
            f"Original: {song['original_key'] or '—'}"
        )
        self.bpm_input.setText(str(song["bpm"] or ""))
        self.key_input.setText(song["musical_key"] or "")
        self.original_key_input.setText(song["original_key"] or "")
        # (bloco removido — notas de palco e cifras não são mais exibidas aqui)
        # self.stage_notes_input.setText(song["stage_notes"] or "")
        # chord_rows = self.database.connection.execute(
        #     "SELECT note_fmt, start_seconds, end_seconds, tempo FROM song_chords WHERE song_id = ? ORDER BY start_seconds",
        #     (song_id,),
        # ).fetchall()
        # self.chords.setRowCount(0)
        # for chord in chord_rows:
        #     row_index = self.chords.rowCount()
        #     self.chords.insertRow(row_index)
        #     values = (
        #         chord["note_fmt"],
        #         f"{chord['start_seconds']:.2f}s",
        #         f"{chord['end_seconds']:.2f}s",
        #         str(chord["tempo"] or "—"),
        #     )
        #     for column, value in enumerate(values):
        #         self.chords.setItem(row_index, column, QTableWidgetItem(value))
        self.waveform.set_track(max(song["duration_ms"], self.player.duration(), 1), [(row["name"], row["start_ms"]) for row in sections])
        self.refresh_sections()

    def clear_song(self) -> None:
        self.song_id = None
        self.player.stop()
        self.loop_player.stop()
        self.player.setSource(QUrl())
        self.song_label.setText("Nenhuma música selecionada")
        self.metadata_label.setText("BPM: — | Tom: — | Cifras: —")
        self.bpm_input.clear()
        self.key_input.clear()
        self.original_key_input.clear()
        self.markers.setRowCount(0)
        self.section_ids = []
        self.waveform.set_track(1, [])

    def export_markers(self) -> None:
        if self.song_id is None:
            QMessageBox.information(self, "Música", "Selecione uma música primeiro.")
            return
        song = self.database.song(self.song_id)
        if not song:
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Exportar marcadores", f"{song['title']}.markers.json", "JSON (*.json)"
        )
        if not path:
            return
        payload = {
            "format": "live-setlists-markers",
            "version": 1,
            "songs": [{
                "file_name": Path(song["file_path"]).name,
                "title": song["title"],
                "artist": song["artist"] or "",
                "duration_ms": song["duration_ms"] or 0,
                "bpm": song["bpm"],
                "original_key": song["original_key"] or "",
                "musical_key": song["musical_key"] or "",
                "sections": [
                    {
                        "name": row["name"],
                        "start_ms": row["start_ms"],
                        **({"end_ms": row["end_ms"]} if row["end_ms"] is not None else {}),
                    }
                    for row in self.database.sections(self.song_id)
                ],
                "chords": [
                    {
                        "note": row["note"],
                        "note_fmt": row["note_fmt"],
                        "start": row["start_seconds"],
                        "end": row["end_seconds"],
                        "tempo": row["tempo"],
                    }
                    for row in self.database.song_chords(self.song_id)
                ],
            }],
        }
        Path(path).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        QMessageBox.information(self, "Exportação", "Marcadores exportados.")

    def refresh_loops(self) -> None:
        self.loop_player.stop()
        song = self.database.song(self.song_id) if self.song_id is not None else None
        saved = (song["loop_path"] if song else "") or ""
        self.loop_combo.clear()
        self.loop_combo.addItem("Sem loop", "")
        for category, name, asset_path in loops.loop_catalog():
            self.loop_combo.addItem(f"[{category}] {name}", asset_path)
        if saved and self.loop_combo.findData(saved) < 0:
            self.loop_combo.addItem(f"(não encontrado) {Path(saved).name}", saved)
        self.loop_combo.setCurrentIndex(max(0, self.loop_combo.findData(saved)))
        volume = song["loop_volume"] if song else None
        self.loop_volume.setValue(80 if volume is None else volume)
        self.loop_output.setVolume(self.loop_volume.value() / 100)

    def save_song_loop(self, *_: object) -> None:
        if self.song_id is None:
            return
        path = self.loop_combo.currentData() or ""
        song = self.database.song(self.song_id)
        changed = song is not None and path != (song["loop_path"] or "")
        self.database.set_song_loop(self.song_id, path, self.loop_volume.value())
        if changed:
            playing = self.loop_player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
            self.loop_player.stop()
            if playing and path:
                self.play_loop()

    def play_loop(self) -> None:
        path = loops.loop_file(self.loop_combo.currentData() or "")
        if path is None:
            QMessageBox.information(self, "Loop", "Selecione um loop disponível (ou defina a pasta de loops).")
            return
        self.loop_player.setSource(QUrl.fromLocalFile(str(path)))
        self.loop_player.play()

    def choose_loops_dir(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Selecione assets/sounds/loops do projeto Android")
        if folder:
            loops.save_setting("loops_dir", folder)
            self.refresh_loops()

    def hideEvent(self, event) -> None:
        self.loop_player.stop()
        super().hideEvent(event)

    def ask_markers_json(self) -> str | None:
        dialog = QDialog(self)
        dialog.setWindowTitle("Importar Marcadores (JSON)")
        dialog.resize(520, 380)
        text = QPlainTextEdit()
        text.setPlaceholderText('{"sections": [{"name": "Intro", "start_time": "00:00"}]}')

        def open_file() -> None:
            path, _ = QFileDialog.getOpenFileName(dialog, "Abrir JSON", "", "JSON (*.json)")
            if not path:
                return
            try:
                text.setPlainText(Path(path).read_text(encoding="utf-8-sig"))
            except (OSError, UnicodeError) as error:
                QMessageBox.warning(dialog, "Importação", f"Não foi possível ler o arquivo: {error}")

        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel("Cole o JSON abaixo ou abra um arquivo:"))
        layout.addWidget(text)
        buttons = QHBoxLayout()
        for label, slot in (("Abrir arquivo .json…", open_file), ("Importar", dialog.accept), ("Cancelar", dialog.reject)):
            button = QPushButton(label)
            button.clicked.connect(slot)
            buttons.addWidget(button)
        layout.addLayout(buttons)
        return text.toPlainText() if dialog.exec() == QDialog.DialogCode.Accepted else None

    def import_sections(self, payload: object) -> None:
        song = self.database.song(self.song_id) if self.song_id is not None else None
        if not song:
            raise ValueError("Selecione uma música primeiro.")
        sections = loops.parse_sections(payload)
        current = len(self.database.sections(self.song_id))
        if current and QMessageBox.question(
            self, "Importação", f"Substituir as {current} seção(ões) atuais por {len(sections)}?"
        ) != QMessageBox.StandardButton.Yes:
            return
        self.database.replace_sections(self.song_id, sections)
        self.refresh_sections()
        message = f"{len(sections)} seção(ões) importada(s)."
        duration = song["duration_ms"] or 0
        late = sum(1 for _, start in sections if duration and start > duration)
        if late:
            message += f"\nAtenção: {late} começa(m) depois do fim da música."
        QMessageBox.information(self, "Importação", message)

    def import_markers(self) -> None:
        text = self.ask_markers_json()
        if text is None:
            return
        try:
            payload = json.loads(text.lstrip("\ufeff"))
            if not isinstance(payload, dict):
                raise ValueError("O JSON precisa ser um objeto.")
            if "sections" in payload:
                self.import_sections(payload)
                return
            if payload.get("format") != "live-setlists-markers" or payload.get("version") != 1:
                raise ValueError("Formato de marcadores incompatível.")
            imported = 0
            for item in payload.get("songs", []):
                candidates = self.database.songs()
                song = next(
                    (
                        row for row in candidates
                        if Path(row["file_path"]).name.casefold() == str(item.get("file_name", "")).casefold()
                        or row["title"].casefold() == str(item.get("title", "")).casefold()
                    ),
                    None,
                )
                if not song:
                    continue
                self.database.update_song_metadata(
                    song["id"],
                    item.get("bpm"),
                    item.get("musical_key") or "",
                    item.get("original_key") or "",
                )
                sections = [
                    (str(section.get("name") or "Seção"), int(section.get("start_ms") or 0))
                    for section in item.get("sections", [])
                ]
                self.database.replace_sections(song["id"], sections)
                if item.get("chords"):
                    self.database.replace_chords(song["id"], item["chords"])
                imported += 1
            if self.song_id is not None:
                self.load_song(self.song_id)
            QMessageBox.information(self, "Importação", f"{imported} música(s) atualizada(s).")
        except (OSError, ValueError, json.JSONDecodeError, sqlite3.Error) as error:
            QMessageBox.warning(self, "Importação", f"Falha ao importar: {error}")

    def refresh_sections(self) -> None:
        if self.song_id is None:
            return
        song = self.database.song(self.song_id)
        if not song:
            return
        sections = self.database.sections(self.song_id)
        duration_ms = max(song["duration_ms"], self.player.duration(), 1)
        self.waveform.set_track(duration_ms, [(row["name"], row["start_ms"]) for row in sections])
        self.markers.setRowCount(0)
        self.section_ids = []
        for row in sections:
            self.add_marker_row(row)

    def on_position_changed(self, value: int) -> None:
        self.position.setValue(value)
        self.waveform.set_position(value)

    def on_duration_changed(self, value: int) -> None:
        self.position.setRange(0, value)
        self.waveform.duration_ms = max(value, 1)
        self.waveform.update()
        if self.song_id is not None and value > 0:
            self.database.update_song_duration(self.song_id, value)

    def toggle_play_pause(self) -> None:
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
        else:
            self.player.play()
            self.update_metronome()

    def add_marker(self) -> None:
        if self.song_id is None:
            QMessageBox.information(self, "Música", "Selecione uma música na biblioteca primeiro.")
            return
        position_ms = self.player.position()
        was_playing = self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
        if was_playing:
            self.player.pause()
        dialog = MarkerDialog(self, position_ms)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            name = dialog.name.toPlainText().strip()
            if name:
                self.database.add_section(self.song_id, name, position_ms, None)
                self.refresh_sections()
        self.player.setPosition(position_ms)
        if was_playing:
            self.player.play()
            self.update_metronome()

    def move_marker(self, marker_index: int, position_ms: int) -> None:
        if marker_index >= len(self.section_ids):
            return
        self.database.move_section(self.section_ids[marker_index], position_ms)
        self.refresh_sections()

    def show_ai_prompt_modal(self) -> None:
        print("[DEBUG] Botão Prompt de IA clicado!")
        if self.song_id is None:
            QMessageBox.information(self, "Música", "Selecione uma música primeiro.")
            return
            
        song = self.database.song(self.song_id)
        if not song:
            return
        
        # Acesso seguro via colchetes
        youtube_url = song["youtube_url"] if "youtube_url" in song.keys() and song["youtube_url"] else "URL não encontrada"
        title = song["title"] if "title" in song.keys() and song["title"] else "Título desconhecido"
        
        prompt_text = (
            "Faça um json com as seções da musica no padrao:\n\n"
            "{\n"
            '  "sections": [\n'
            '    { "name": "Intro", "start_time": "00:00" },\n'
            '    { "name": "Verso 1", "start_time": "00:18" },\n'
            '    { "name": "Refrão", "start_time": "00:42" },\n'
            '    { "name": "Ponte", "start_time": "01:25" }\n'
            "  ]\n"
            "}\n\n"
            f"para a musica: {youtube_url} ({title})\n\n"
            "Onde colocar Climax, Quebra, Encerramento, sempre colocar um pedaço da musica "
            "(ex: \"vivemos por fé\", \"estamos de pé\") algo desse tipo, para indicar o que sera cantado. "
            "Hoje meu sistema reconhece como marcação tudo porem so pinta colorido Intro, Verso, Refrão, "
            "Pré-refrão, ponte, solo, fim."
        )
        
        # Modal leve, idêntico ao estilo do MarkerDialog
        dialog = QDialog(self)
        dialog.setWindowTitle("Prompt para IA de Seções")
        dialog.setMinimumWidth(450)
        
        layout = QFormLayout(dialog)
        
        info_label = QLabel("Copie o texto abaixo e cole no ChatGPT, Gemini ou Qwen:")
        info_label.setWordWrap(True)
        info_label.setStyleSheet("color: #a1a1aa; margin-bottom: 8px;")
        layout.addRow(info_label)
        
        text_edit = QPlainTextEdit(prompt_text)
        text_edit.setReadOnly(True)
        text_edit.setFixedHeight(250)
        layout.addRow("Prompt:", text_edit)
        
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Copiar e Fechar")
        buttons.button(QDialogButtonBox.StandardButton.Ok).setStyleSheet(
            "background-color: #10b981; color: white; font-weight: bold; padding: 6px 12px; border-radius: 6px;"
        )
        
        def copy_and_close():
            QGuiApplication.clipboard().setText(prompt_text)
            print("[DEBUG] Prompt copiado com sucesso!")
            dialog.accept()
            
        buttons.accepted.connect(copy_and_close)
        layout.addRow(buttons)
        
        dialog.exec()

    def _copy_prompt_to_clipboard(self, text: str, dialog: QDialog) -> None:
        QGuiApplication.clipboard().setText(text)
        QMessageBox.information(dialog, "Copiado", "Prompt copiado para a área de transferência!")

    def open_chordify_login_window(self) -> None:
        try:
            profile = open_chordify_login()
        except Exception as exc:
            QMessageBox.critical(self, "Chordify", f"Não foi possível abrir o Chrome:\n{exc}")
            return
        QMessageBox.information(
            self,
            "Login do Chordify",
            "Faça login no Chordify (e resolva a verificação do Cloudflare) na janela "
            "do Chrome que foi aberta.\n\nDepois FECHE essa janela e clique em "
            "'Buscar BPM, tom e cifras'.\n\n"
            f"Perfil: {profile}",
        )

    def fetch_chordify_metadata(self) -> None:
        if self.song_id is None:
            QMessageBox.information(self, "Música", "Selecione uma música na biblioteca primeiro.")
            return
        song = self.database.song(self.song_id)
        youtube_id = youtube_id_from_filename(song["file_path"]) if song else None
        if not youtube_id:
            QMessageBox.warning(
                self,
                "YouTube ID ausente",
                "O nome do arquivo precisa conter o ID entre colchetes, por exemplo: musica [abc12345678].mp3",
            )
            return
        self.chordify_button.setEnabled(False)
        self.chordify_button.setText("Consultando Chordify...")
        try:
            metadata = fetch_chordify(youtube_id)
            self.database.update_chordify_metadata(
                self.song_id, metadata["bpm"], metadata["musical_key"]
            )
            self.database.replace_chords(self.song_id, metadata["chords"])
            self.load_song(self.song_id)
            self.metadata_saved.emit(self.song_id)
            QMessageBox.information(self, "Chordify", f"{len(metadata['chords'])} acordes salvos.")
        except Exception as exc:
            QMessageBox.critical(self, "Chordify", f"Não foi possível obter os dados:\n{exc}")
        finally:
            self.chordify_button.setEnabled(True)
            self.chordify_button.setText("Buscar BPM, tom e cifras")

    def save_song_metadata(self) -> None:
        if self.song_id is None:
            return
        raw_bpm = self.bpm_input.text().strip().replace(",", ".")
        try:
            bpm = float(raw_bpm) if raw_bpm else None
            if bpm is not None and bpm <= 0:
                raise ValueError
        except ValueError:
            QMessageBox.warning(self, "BPM inválido", "Informe um BPM positivo, por exemplo 128.")
            return
        musical_key = self.key_input.text().strip()
        original_key = self.original_key_input.text().strip()
        if not original_key:
            QMessageBox.warning(self, "Tom original ausente", "Informe o tom original da música.")
            return
        self.database.update_song_metadata(self.song_id, bpm, musical_key, original_key)
        self.load_song(self.song_id)
        self.metadata_saved.emit(self.song_id)

    # def save_stage_notes(self) -> None:
    #     if self.song_id is not None:
    #         self.database.update_stage_notes(self.song_id, self.stage_notes_input.text().strip())
    #         self.load_song(self.song_id)

    def add_marker_row(self, row: sqlite3.Row) -> None:
        index = self.markers.rowCount()
        self.section_ids.append(row["id"])
        self.markers.insertRow(index)
        self.markers.setItem(index, 0, QTableWidgetItem(row["name"]))
        self.markers.setItem(index, 1, QTableWidgetItem(f"{row['start_ms'] / 1000:.2f}s"))
        button = QPushButton("Excluir")
        button.clicked.connect(lambda: self.database.delete_section(row["id"]) or self.load_song(self.song_id or 0))
        self.markers.setCellWidget(index, 2, button)


class SetlistCard(QFrame):
    """Card de setlist na coluna esquerda."""
    selected = Signal(int)
    rename_requested = Signal(int)
    delete_requested = Signal(int)

    def __init__(self, row: sqlite3.Row, is_synced: bool, is_selected: bool, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setlist_id = int(row["id"])
        self.setFixedHeight(90)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        border = "#00BFA5" if is_selected else "#27272a"
        bg = "#1e293b" if is_selected else "#141519"
        
        # CSS com QLabel sem borda para evitar o problema de bordas verdes
        self.setStyleSheet(
            f"QFrame {{ background: {bg}; border: 2px solid {border}; border-radius: 10px; }}"
            "QLabel { border: none; background: transparent; }"
            "QPushButton { border: none; background: transparent; }"
        )

        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 10, 10, 10)
        layout.setSpacing(8)

        # Info (nome + meta)
        info_layout = QVBoxLayout()
        info_layout.setSpacing(4)

        name_label = QLabel(row["name"])
        name_label.setStyleSheet("color: #f8fafc; font-size: 14px; font-weight: 600; border: none; background: transparent;")
        info_layout.addWidget(name_label)

        meta = QLabel(row.get("meta", "0 músicas • 0:00"))
        meta.setStyleSheet("color: #94a3b8; font-size: 11px; border: none; background: transparent;")
        info_layout.addWidget(meta)

        layout.addLayout(info_layout, 1)

        # Indicador de sincronização
        if is_synced:
            sync_icon = QLabel("📱")
            sync_icon.setToolTip("Sincronizada com o tablet")
            sync_icon.setStyleSheet("font-size: 14px; border: none; background: transparent;")
            layout.addWidget(sync_icon)

        # Botões compactos (sempre visíveis)
        btn_layout = QVBoxLayout()
        btn_layout.setSpacing(6)
        btn_layout.setContentsMargins(0, 0, 0, 0)

        rename_btn = QPushButton("✏️")
        rename_btn.setFixedSize(28, 28)
        rename_btn.setToolTip("Renomear setlist")
        rename_btn.setStyleSheet(
            "QPushButton { background: #334155; color: #f8fafc; border: none; border-radius: 6px; font-size: 14px; }"
            "QPushButton:hover { background: #00BFA5; color: #0f172a; }"
        )
        rename_btn.clicked.connect(lambda: self.rename_requested.emit(self.setlist_id))
        btn_layout.addWidget(rename_btn)

        delete_btn = QPushButton("🗑️")
        delete_btn.setFixedSize(28, 28)
        delete_btn.setToolTip("Excluir setlist")
        delete_btn.setStyleSheet(
            "QPushButton { background: #334155; color: #f8fafc; border: none; border-radius: 6px; font-size: 14px; }"
            "QPushButton:hover { background: #ef4444; color: white; }"
        )
        delete_btn.clicked.connect(lambda: self.delete_requested.emit(self.setlist_id))
        btn_layout.addWidget(delete_btn)

        layout.addLayout(btn_layout)

    def mousePressEvent(self, event) -> None:
        # Só seleciona se não clicou nos botões
        if event.button() == Qt.MouseButton.LeftButton:
            child = self.childAt(event.pos())
            if not isinstance(child, QPushButton):
                self.selected.emit(self.setlist_id)
        super().mousePressEvent(event)
        
class LibrarySongCard(QFrame):
    """Card de música na coluna central (biblioteca)."""
    add_to_setlist = Signal(int)
    song_selected = Signal(int)

    def __init__(self, row: sqlite3.Row, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.song_id = int(row["id"])
        self.setFixedHeight(88)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setStyleSheet(
            "QFrame { background: #1e293b; border: 1px solid #27272a; border-radius: 10px; }"
            "QFrame:hover { border: 1px solid #3f3f46; }"
            "QLabel { border: none; background: transparent; }"  # <--- ADICIONADO
        )

        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(10)

        # Thumbnail
        thumb = QLabel()
        thumb.setFixedSize(72, 72)
        thumb.setScaledContents(True)
        thumb.setStyleSheet("border-radius: 6px;")
        thumb.setPixmap(song_thumbnail_pixmap(row["title"], row.get("thumbnail"), 72, 72))
        layout.addWidget(thumb)

        # Info
        info = QVBoxLayout()
        info.setSpacing(3)

        title = QLabel(row["title"])
        title.setStyleSheet("color: #f8fafc; font-size: 13px; font-weight: 600;")
        title.setWordWrap(True)
        info.addWidget(title)

        artist = QLabel(row.get("artist") or "—")
        artist.setStyleSheet("color: #94a3b8; font-size: 11px;")
        info.addWidget(artist)

        bpm = row.get("bpm") or "—"
        key = row.get("musical_key") or row.get("original_key") or "—"
        duration = format_time(int(row.get("duration_ms") or 0))
        meta = QLabel(f"{bpm} BPM • Tom: {key} • {duration}")
        meta.setStyleSheet("color: #64748b; font-size: 10px;")
        info.addWidget(meta)

        layout.addLayout(info, 1)

        # Botão +
        add_btn = QPushButton("+")
        add_btn.setFixedSize(32, 32)
        add_btn.setStyleSheet(
            "QPushButton { background: #00BFA5; color: #0f172a; border: none; "
            "border-radius: 16px; font-size: 18px; font-weight: bold; }"
            "QPushButton:hover { background: #14d4b8; }"
        )
        add_btn.setToolTip("Adicionar à setlist ativa")
        add_btn.clicked.connect(lambda: self.add_to_setlist.emit(self.song_id))
        layout.addWidget(add_btn)

    def mouseDoubleClickEvent(self, event) -> None:
        self.song_selected.emit(self.song_id)
        super().mouseDoubleClickEvent(event)


class SetlistSongCard(QFrame):
    """Card de música na coluna direita (ordem do repertório)."""
    move_up = Signal(int)
    move_down = Signal(int)
    remove = Signal(int)

    def __init__(self, row: sqlite3.Row, position: int, key_transition: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.song_id = int(row["id"])
        self.setFixedHeight(96)
        self.setStyleSheet(
            "QFrame { background: #1e293b; border: 1px solid #27272a; border-radius: 10px; }"
            "QLabel { border: none; background: transparent; }"  # <--- ADICIONADO
        )

        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(10)

        # Número + alça drag
        number_layout = QVBoxLayout()
        number_layout.setSpacing(4)

        number = QLabel(str(position))
        number.setAlignment(Qt.AlignmentFlag.AlignCenter)
        number.setStyleSheet(
            "QLabel { background: #00BFA5; color: #0f172a; font-size: 14px; font-weight: bold; "
            "border-radius: 12px; padding: 4px; }"
        )
        number.setFixedSize(28, 28)
        number_layout.addWidget(number)

        drag_handle = QLabel("⋮⋮")
        drag_handle.setAlignment(Qt.AlignmentFlag.AlignCenter)
        drag_handle.setStyleSheet("color: #64748b; font-size: 14px;")
        drag_handle.setCursor(Qt.CursorShape.OpenHandCursor)
        number_layout.addWidget(drag_handle)

        layout.addLayout(number_layout)

        # Thumbnail
        thumb = QLabel()
        thumb.setFixedSize(72, 72)
        thumb.setScaledContents(True)
        thumb.setStyleSheet("border-radius: 6px;")
        thumb.setPixmap(song_thumbnail_pixmap(row["title"], row.get("thumbnail"), 72, 72))
        layout.addWidget(thumb)

        # Info
        info = QVBoxLayout()
        info.setSpacing(3)

        title = QLabel(row["title"])
        title.setStyleSheet("color: #f8fafc; font-size: 13px; font-weight: 600;")
        title.setWordWrap(True)
        info.addWidget(title)

        artist = QLabel(row.get("artist") or "—")
        artist.setStyleSheet("color: #94a3b8; font-size: 11px;")
        info.addWidget(artist)

        bpm = row.get("bpm") or "—"
        key = row.get("musical_key") or row.get("original_key") or "—"
        duration = format_time(int(row.get("duration_ms") or 0))
        meta = QLabel(f"{bpm} BPM • Tom: {key} • {duration}")
        meta.setStyleSheet("color: #64748b; font-size: 10px;")
        info.addWidget(meta)

        layout.addLayout(info, 1)

        # Transição de tom
        if key_transition:
            transition = QLabel(key_transition)
            transition.setAlignment(Qt.AlignmentFlag.AlignCenter)
            transition.setStyleSheet(
                "QLabel { background: #334155; color: #fbbf24; font-size: 10px; font-weight: bold; "
                "border-radius: 6px; padding: 4px 6px; }"
            )
            layout.addWidget(transition)

        # Botões compactos
        btn_layout = QVBoxLayout()
        btn_layout.setSpacing(4)

        for label, signal, tooltip in [
            ("▲", self.move_up, "Subir"),
            ("▼", self.move_down, "Descer"),
            ("✕", self.remove, "Remover"),
        ]:
            btn = QPushButton(label)
            btn.setFixedSize(26, 24)
            color = "#ef4444" if label == "✕" else "#94a3b8"
            hover = "#ef4444" if label == "✕" else "#00BFA5"
            btn.setStyleSheet(
                f"QPushButton {{ background: transparent; color: {color}; border: none; font-size: 12px; }}"
                f"QPushButton:hover {{ color: {hover}; }}"
            )
            btn.setToolTip(tooltip)
            btn.clicked.connect(lambda checked, s=signal: s.emit(self.song_id))
            btn_layout.addWidget(btn)

        layout.addLayout(btn_layout)

class SetlistPage(QWidget):
    setlist_changed = Signal()
    open_live_requested = Signal()

    def __init__(self, database: Database) -> None:
        super().__init__()
        self.database = database
        self.current_setlist_id: int | None = None
        self.search_query = ""
        self.active_filter = "Todas"

        # ===== Coluna Esquerda — Setlists =====
        self.setlist_header = QHBoxLayout()
        self.setlist_header.addWidget(QLabel("<b>Setlists</b>"))
        self.setlist_header.addStretch()
        self.new_setlist_btn = QPushButton("+ Novo")
        self.new_setlist_btn.setStyleSheet(
            "QPushButton { background: #00BFA5; color: #0f172a; border: none; "
            "border-radius: 6px; padding: 6px 12px; font-weight: bold; }"
            "QPushButton:hover { background: #14d4b8; }"
        )
        self.new_setlist_btn.clicked.connect(self.create_setlist)
        self.setlist_header.addWidget(self.new_setlist_btn)

        self.setlist_scroll_area = QScrollArea()
        self.setlist_scroll_area.setWidgetResizable(True)
        self.setlist_scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setlist_container = QWidget()
        self.setlist_layout = QVBoxLayout(self.setlist_container)
        self.setlist_layout.setSpacing(8)
        self.setlist_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.setlist_scroll_area.setWidget(self.setlist_container)

        left_panel = QWidget()
        left_layout = QVBoxLayout(left_panel)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.addLayout(self.setlist_header)
        left_layout.addWidget(self.setlist_scroll_area, 1)

        # ===== Coluna Central — Biblioteca =====
        lib_header = QLabel("<b>Biblioteca</b>")
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Buscar música, artista ou tom...")
        self.search_input.setStyleSheet(
            "QLineEdit { background: #1e293b; border: 1px solid #334155; border-radius: 6px; "
            "padding: 6px 10px; color: #f8fafc; }"
        )
        self.search_input.textChanged.connect(self._on_search_changed)

        self.filter_bar = QHBoxLayout()
        self.filter_bar.setSpacing(6)
        for label in ("Todas", "Com Loop", "Por Tom", "Recentes"):
            btn = QPushButton(label)
            btn.setCheckable(True)
            btn.setChecked(label == "Todas")
            btn.setStyleSheet(self._filter_style(label == "Todas"))
            btn.clicked.connect(lambda checked, l=label: self._on_filter_clicked(l))
            self.filter_bar.addWidget(btn)
        self.filter_bar.addStretch()

        self.library_scroll_area = QScrollArea()
        self.library_scroll_area.setWidgetResizable(True)
        self.library_scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.library_container = QWidget()
        self.library_layout = QVBoxLayout(self.library_container)
        self.library_layout.setSpacing(8)
        self.library_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.library_scroll_area.setWidget(self.library_container)

        center_panel = QWidget()
        center_layout = QVBoxLayout(center_panel)
        center_layout.setContentsMargins(0, 0, 0, 0)
        center_layout.addWidget(lib_header)
        center_layout.addWidget(self.search_input)
        center_layout.addLayout(self.filter_bar)
        center_layout.addWidget(self.library_scroll_area, 1)

        # ===== Coluna Direita — Ordem do Repertório =====
        self.order_header = QLabel("<b>Ordem do Repertório</b>")
        self.order_summary = QLabel("—")
        self.order_summary.setStyleSheet("color: #94a3b8; font-size: 12px;")
        self.open_live_btn = QPushButton("▶ Abrir no Ao Vivo")
        self.open_live_btn.setStyleSheet(
            "QPushButton { background: #00BFA5; color: #0f172a; border: none; "
            "border-radius: 6px; padding: 8px 14px; font-weight: bold; }"
            "QPushButton:hover { background: #14d4b8; }"
            "QPushButton:disabled { background: #334155; color: #64748b; }"
        )
        self.open_live_btn.setEnabled(False)
        self.open_live_btn.clicked.connect(self.open_in_live)

        self.order_scroll_area = QScrollArea()
        self.order_scroll_area.setWidgetResizable(True)
        self.order_scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.order_container = QWidget()
        self.order_layout = QVBoxLayout(self.order_container)
        self.order_layout.setSpacing(8)
        self.order_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.order_scroll_area.setWidget(self.order_container)

        self.history_link = QPushButton("📜 Histórico de execuções")
        self.history_link.setStyleSheet(
            "QPushButton { background: transparent; color: #64748b; border: none; "
            "text-align: left; padding: 4px; font-size: 11px; }"
            "QPushButton:hover { color: #00BFA5; }"
        )
        self.history_link.clicked.connect(self.show_history)

        right_panel = QWidget()
        right_layout = QVBoxLayout(right_panel)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.addWidget(self.order_header)
        right_layout.addWidget(self.order_summary)
        right_layout.addWidget(self.open_live_btn)
        right_layout.addWidget(self.order_scroll_area, 1)
        right_layout.addWidget(self.history_link)

        # ===== Layout principal =====
        main_layout = QHBoxLayout(self)
        main_layout.setSpacing(12)
        main_layout.addWidget(left_panel, 1)
        main_layout.addWidget(center_panel, 2)
        main_layout.addWidget(right_panel, 2)

        self.refresh()

    # ===== Helpers de estilo =====
    @staticmethod
    def _filter_style(active: bool) -> str:
        if active:
            return ("QPushButton { background: #00BFA5; color: #0f172a; border: none; "
                    "border-radius: 12px; padding: 4px 10px; font-size: 11px; font-weight: bold; }")
        return ("QPushButton { background: #1e293b; color: #94a3b8; border: 1px solid #334155; "
                "border-radius: 12px; padding: 4px 10px; font-size: 11px; }"
                "QPushButton:hover { border-color: #00BFA5; color: #f8fafc; }")

    # ===== Filtros e busca =====
    def _on_filter_clicked(self, label: str) -> None:
        self.active_filter = label
        for btn in self.filter_bar.findChildren(QPushButton):
            btn.setStyleSheet(self._filter_style(btn.text() == label))
        self._render_library()

    def _on_search_changed(self, text: str) -> None:
        self.search_query = text.strip().casefold()
        self._render_library()

    def _filtered_songs(self) -> list[sqlite3.Row]:
        songs = self.database.songs()
        if self.search_query:
            filtered = []
            for s in songs:
                title = s["title"] if "title" in s.keys() else ""
                artist = s["artist"] if "artist" in s.keys() else ""
                musical_key = s["musical_key"] if "musical_key" in s.keys() else ""
                original_key = s["original_key"] if "original_key" in s.keys() else ""
                if (self.search_query in (title or "").casefold()
                    or self.search_query in (artist or "").casefold()
                    or self.search_query in (musical_key or "").casefold()
                    or self.search_query in (original_key or "").casefold()):
                    filtered.append(s)
            songs = filtered
        if self.active_filter == "Com Loop":
            songs = [s for s in songs if "loop_path" in s.keys() and s["loop_path"]]
        elif self.active_filter == "Por Tom":
            songs = [s for s in songs if ("musical_key" in s.keys() and s["musical_key"]) or ("original_key" in s.keys() and s["original_key"])]
        elif self.active_filter == "Recentes":
            songs = sorted(songs, key=lambda s: s["id"] if "id" in s.keys() else 0, reverse=True)[:30]
        return songs
    
    # ===== Renderização =====
    def refresh(self) -> None:
        self._render_setlists()
        self._render_library()
        self._render_order()

    def _render_setlists(self) -> None:
        while self.setlist_layout.count():
            item = self.setlist_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        synced_ids = self.database.synchronized_setlist_ids()
        for row in self.database.setlists():
            sid = int(row["id"])
            count = self.database.setlist_song_count(sid)
            duration = format_time(self.database.setlist_duration_ms(sid))
            # Converte sqlite3.Row para dict para poder adicionar campo "meta"
            row_dict = {
                "id": row["id"],
                "name": row["name"],
                "meta": f"{count} música{'s' if count != 1 else ''} • {duration}",
            }
            card = SetlistCard(
                row_dict,
                is_synced=sid in synced_ids,
                is_selected=(self.current_setlist_id == sid),
            )
            card.selected.connect(self.select_setlist)
            card.rename_requested.connect(self.rename_setlist)
            card.delete_requested.connect(self.delete_setlist)
            self.setlist_layout.addWidget(card)
        self.setlist_layout.addStretch()
    
    def _render_library(self) -> None:
        while self.library_layout.count():
            item = self.library_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        for row in self._filtered_songs():
            # Converte sqlite3.Row para dict
            row_dict = {
                "id": row["id"],
                "title": row["title"],
                "artist": row["artist"] if "artist" in row.keys() else "",
                "bpm": row["bpm"] if "bpm" in row.keys() else None,
                "musical_key": row["musical_key"] if "musical_key" in row.keys() else "",
                "original_key": row["original_key"] if "original_key" in row.keys() else "",
                "duration_ms": row["duration_ms"] if "duration_ms" in row.keys() else 0,
                "thumbnail": row["thumbnail"] if "thumbnail" in row.keys() else None,
            }
            card = LibrarySongCard(row_dict)
            card.add_to_setlist.connect(self.add_song_by_id)
            card.song_selected.connect(self.select_song_in_library)
            self.library_layout.addWidget(card)
        self.library_layout.addStretch()
   
    def _render_order(self) -> None:
        while self.order_layout.count():
            item = self.order_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        if self.current_setlist_id is None:
            self.order_summary.setText("Nenhuma setlist selecionada")
            self.open_live_btn.setEnabled(False)
            empty = QLabel("Selecione uma setlist à esquerda.")
            empty.setStyleSheet("color: #64748b; font-size: 13px; padding: 20px;")
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.order_layout.addWidget(empty)
            self.order_layout.addStretch()
            return

        setlist_row = next(
            (r for r in self.database.setlists() if int(r["id"]) == self.current_setlist_id), None
        )
        if not setlist_row:
            return

        songs = self.database.setlist_songs(self.current_setlist_id)
        count = len(songs)
        # sqlite3.Row não tem .get(), use colchetes com verificação de chave
        total_ms = sum(int(s["duration_ms"] if "duration_ms" in s.keys() and s["duration_ms"] else 0) for s in songs)
        self.order_summary.setText(f"{setlist_row['name']} — {count} música{'s' if count != 1 else ''} • {format_time(total_ms)}")
        self.open_live_btn.setEnabled(count > 0)

        if not songs:
            empty = QLabel("Adicione músicas da biblioteca usando o botão +")
            empty.setStyleSheet("color: #64748b; font-size: 13px; padding: 20px;")
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.order_layout.addWidget(empty)
            self.order_layout.addStretch()
            return

        prev_key = None
        for idx, song in enumerate(songs, start=1):
            # Acesso seguro via colchetes
            song_key = ""
            if "musical_key" in song.keys():
                song_key = song["musical_key"] or ""
            if not song_key and "original_key" in song.keys():
                song_key = song["original_key"] or ""
            transition = ""
            if prev_key and song_key and prev_key != song_key:
                transition = f"{prev_key} → {song_key}"
            card = SetlistSongCard(dict(song), position=idx, key_transition=transition)
            card.move_up.connect(lambda sid=song["id"]: self.move_song(-1, sid))
            card.move_down.connect(lambda sid=song["id"]: self.move_song(1, sid))
            card.remove.connect(self.remove_song_by_id)
            self.order_layout.addWidget(card)
            prev_key = song_key

        self.order_layout.addStretch()

    # ===== Ações =====
    def select_setlist(self, setlist_id: int) -> None:
        self.current_setlist_id = setlist_id
        self._render_setlists()
        self._render_order()

    def select_song_in_library(self, song_id: int) -> None:
        # Apenas para futura integração (ex.: abrir editor)
        pass

    def add_song_by_id(self, song_id: int) -> None:
        if self.current_setlist_id is None:
            QMessageBox.information(self, "Setlist", "Selecione uma setlist primeiro.")
            return
        self.database.add_to_setlist(self.current_setlist_id, song_id)
        self._render_order()  # Renderiza a ordem após adicionar
        self._render_setlists()  # Atualiza a contagem de músicas
        self.setlist_changed.emit()

    def remove_song_by_id(self, song_id: int) -> None:
        if self.current_setlist_id is None:
            return
        self.database.remove_from_setlist(self.current_setlist_id, song_id)
        self._render_order()
        self._render_setlists()
        self.setlist_changed.emit()

    def move_song(self, direction: int, song_id: int) -> None:
        if self.current_setlist_id is None:
            return
        self.database.move_in_setlist(self.current_setlist_id, song_id, direction)
        self._render_order()
        self.setlist_changed.emit()

    def create_setlist(self) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle("Novo setlist")
        dialog.setMinimumWidth(360)
        field = QLineEdit()
        field.setPlaceholderText("Nome da setlist")
        field.setStyleSheet(
            "QLineEdit { background: #1e293b; border: 1px solid #334155; border-radius: 6px; "
            "padding: 8px; color: #f8fafc; }"
        )
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout = QVBoxLayout(dialog)
        layout.addWidget(field)
        layout.addWidget(buttons)
        if dialog.exec() == QDialog.DialogCode.Accepted and field.text().strip():
            self.database.create_setlist(field.text().strip())
            self.refresh()
            self.setlist_changed.emit()

    def delete_setlist(self, setlist_id: int) -> None:
        row = next((r for r in self.database.setlists() if int(r["id"]) == setlist_id), None)
        if not row:
            return
        setlist_name = row["name"]
        song_count = self.database.setlist_song_count(setlist_id)
        if song_count:
            answer = QMessageBox.question(
                self, "Remover setlist",
                f"A setlist '{setlist_name}' possui {song_count} música(s).\n"
                "Remover a setlist e liberar essas músicas para a biblioteca?",
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        self.database.delete_setlist(setlist_id)
        if self.current_setlist_id == setlist_id:
            self.current_setlist_id = None
        self.refresh()
        self.setlist_changed.emit()

    def rename_setlist(self, setlist_id: int) -> None:
        row = next((r for r in self.database.setlists() if int(r["id"]) == setlist_id), None)
        if not row:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Renomear setlist")
        dialog.setMinimumWidth(360)
        field = QLineEdit(row["name"])
        field.setStyleSheet(
            "QLineEdit { background: #1e293b; border: 1px solid #334155; border-radius: 6px; "
            "padding: 8px; color: #f8fafc; }"
        )
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout = QVBoxLayout(dialog)
        layout.addWidget(field)
        layout.addWidget(buttons)
        if dialog.exec() == QDialog.DialogCode.Accepted and field.text().strip():
            self.database.rename_setlist(setlist_id, field.text().strip())
            self.refresh()
            self.setlist_changed.emit()

    def open_in_live(self) -> None:
        self.open_live_requested.emit()
        # Sinal para a MainWindow trocar para a aba Ao Vivo
        QMessageBox.information(self, "Ao Vivo", "Função 'Abrir no Ao Vivo' será conectada à MainWindow.")

    def show_history(self) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle("Histórico de execuções")
        dialog.setMinimumWidth(600)
        dialog.setStyleSheet("QDialog { background: #0f172a; } QLabel { color: #f8fafc; }")
        table = QTableWidget(0, 3)
        table.setHorizontalHeaderLabels(["Setlist", "Início", "Duração"])
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        table.setStyleSheet(
            "QTableWidget { background: #1e293b; color: #f8fafc; gridline-color: #334155; }"
            "QHeaderView::section { background: #0f172a; color: #f8fafc; padding: 6px; }"
        )
        for row in self.database.performance_history():
            index = table.rowCount()
            table.insertRow(index)
            values = (row["setlist_name"], row["started_at"], format_time(row["duration_ms"]))
            for column, value in enumerate(values):
                table.setItem(index, column, QTableWidgetItem(str(value)))
        layout = QVBoxLayout(dialog)
        layout.addWidget(table)
        dialog.exec()

class RemoteControlServer:
    def __init__(self, controller: "LivePage", host: str = "0.0.0.0", port: int = 8765) -> None:
        self.controller = controller
        self.server = ThreadingHTTPServer((host, port), self._handler_type())
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def _handler_type(self):
        controller = self.controller

        class Handler(BaseHTTPRequestHandler):
            def _send(self, payload: dict[str, Any], status: int = 200) -> None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _send_html(self) -> None:
                body = """<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Live Setlists Remote</title><style>
body{font:18px system-ui;background:#0f172a;color:#f8fafc;max-width:560px;margin:auto;padding:20px}
button{font-size:20px;padding:14px;margin:5px;border:0;border-radius:10px;background:#334155;color:white}
#state{padding:16px;background:#1e293b;border-radius:10px;margin-bottom:12px}
</style><h1>Live Setlists</h1><div id="state">Carregando...</div>
<button onclick="act('previous-song')">Musica anterior</button><button onclick="act('next-song')">Proxima musica</button><br>
<button onclick="act('previous-section')">Secao anterior</button><button onclick="act('next-section')">Proxima secao</button><br>
<button onclick="act('play')">Play</button><button onclick="act('pause')">Pause</button><button onclick="act('stop')">Stop</button>
<script>
async function load(){let s=await fetch('/api/state').then(r=>r.json());state.innerHTML='<b>'+ (s.song||'Nenhuma musica')+
'<\/b><br>Secao: '+s.section+'<br>Tom: '+(s.key||'—')+' | BPM: '+(s.bpm||'—')+
'<br>Tempo: '+Math.floor(s.position_ms/60000)+':'+String(Math.floor(s.position_ms/1000)%60).padStart(2,'0')+
'<br>'+ (s.playing?'Tocando':'Parado');}
async function act(name){await fetch('/api/'+name,{method:'POST'});load()} load(); setInterval(load,1000);
</script>""".encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                if self.path == "/":
                    self._send_html()
                elif self.path == "/api/state":
                    self._send(controller.remote_state())
                else:
                    self._send({"error": "not_found"}, 404)

            def do_POST(self) -> None:
                routes = {
                    "/api/play": "play",
                    "/api/pause": "pause",
                    "/api/stop": "stop",
                    "/api/next-section": "next-section",
                    "/api/previous-section": "previous-section",
                    "/api/next-song": "next-song",
                    "/api/previous-song": "previous-song",
                }
                action = routes.get(self.path)
                if action is None:
                    self._send({"error": "not_found"}, 404)
                    return
                controller.remote_action.emit(action)
                self._send(controller.remote_state())

            def log_message(self, *_: object) -> None:
                return

        return Handler

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class LivePage(QWidget):
    remote_action = Signal(str)

    def __init__(self, database: Database) -> None:
        super().__init__()
        self.database = database
        self.player = QMediaPlayer()
        self.audio_output = QAudioOutput()
        self.player.setAudioOutput(self.audio_output)
        self.current_songs: list[sqlite3.Row] = []
        self.current_index = -1
        self.current_sections: list[sqlite3.Row] = []
        self.current_chords: list[sqlite3.Row] = []
        self.transpose_steps = 0
        self.song_key_delta = 0
        self.original_key = ""
        self.custom_key = ""
        self.last_horizontal_key = 0.0
        self.current_position_ms = 0
        self.current_section_title = "Nenhuma seção"
        self.section_alert = False
        self.loop_section = False
        self.remote_song_title: str | None = None
        self.remote_bpm: int | None = None
        self.live_bpm: float | None = None
        self.remote_playing = False
        self.countdown_active = False
        self.countin_voice_enabled = True
        self.countin_audio_index = 0
        self.countin_audio_player = QMediaPlayer(self)
        self.countin_audio_output = QAudioOutput(self)
        self.countin_audio_player.setAudioOutput(self.countin_audio_output)
        self.countin_audio_timer = QTimer(self)
        self.countin_audio_timer.setInterval(800)
        self.countin_audio_timer.timeout.connect(self.play_next_countin_voice)
        self.performance_run_id: int | None = None
        self.performance_event_id: int | None = None
        self.performance_started_ms = 0
        self.performance_event_started_ms = 0
        self.metronome_on = False
        self.metronome_muted = False
        self.metronome_volume = 100
        self.metronome_sounds = []
        click_source = QUrl.fromLocalFile(str(metronome_click_path()))
        for _ in range(4):
            sound = QSoundEffect(self)
            sound.setSource(click_source)
            sound.setLoopCount(1)
            sound.setVolume(self.metronome_volume / 100)
            self.metronome_sounds.append(sound)
        self.metronome_sound_index = 0
        self.metronome_timer = QTimer(self)
        self.metronome_timer.timeout.connect(self.metronome_tick)
        self.setlist_combo = QComboBox()
        self.setlist_combo.setPlaceholderText("Selecione uma setlist")
        self.repertoire = QListWidget()
        self.repertoire_toggle = QPushButton("Músicas")
        self.repertoire_toggle.clicked.connect(self.toggle_repertoire)
        self.repertoire_toggle.setVisible(True)
        self.compact_mode = False
        self.current_label = QLabel("ATUAL: —")
        self.current_label.setStyleSheet("font-weight: 700; font-size: 16px;")
        self.current_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.current_label.setWordWrap(False)
        self.current_title = "—"
        self.marquee_offset = 0
        self.sections = QListWidget()
        self.sections.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.key_label = QLabel("Tom: —")
        self.bpm_label = QLabel("BPM: —")
        self.setlist_total_label = QLabel("Duração da setlist: 0:00")
        self.remote_label = QLabel(f"Controle remoto: http://{local_ip_address()}:8765")
        self.remote_label.setStyleSheet("color: #94a3b8; font-size: 11px;")
        self.stage_notes = QLabel("Notas: —")
        self.stage_notes.setWordWrap(True)
        self.stage_notes.setStyleSheet("color: #fbbf24; font-weight: 600;")
        self.metronome_indicator = QLabel("●")
        self.metronome_indicator.setFixedSize(24, 24)
        self.metronome_indicator.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.metronome_indicator.setStyleSheet("color: #475569; font-size: 22px;")
        self.metronome_volume_label = QLabel("Click 100%")
        self.metronome_volume_slider = QSlider(Qt.Orientation.Horizontal)
        self.metronome_volume_slider.setRange(0, 100)
        self.metronome_volume_slider.setValue(self.metronome_volume)
        self.metronome_volume_slider.setFixedWidth(82)
        self.bpm_down = QPushButton("BPM −")
        self.bpm_up = QPushButton("BPM +")
        for button, tooltip in (
            (self.bpm_down, "Diminuir andamento em 1 BPM"),
            (self.bpm_up, "Aumentar andamento em 1 BPM"),
        ):
            button.setFixedSize(58, 30)
            button.setToolTip(tooltip)
        self.bpm_down.clicked.connect(lambda: self.change_live_bpm(-1))
        self.bpm_up.clicked.connect(lambda: self.change_live_bpm(1))
        self.metronome_mute_button = QPushButton()
        self.metronome_mute_button.setFixedSize(32, 30)
        self.metronome_mute_button.setIcon(
            self.style().standardIcon(QStyle.StandardPixmap.SP_MediaVolume)
        )
        self.metronome_mute_button.setToolTip("Silenciar click (C)")
        self.loop_section_button = QPushButton("Loop seção")
        self.loop_section_button.setCheckable(True)
        self.loop_section_button.setToolTip("Repetir a seção atual")
        self.voice_countin_check = QCheckBox("Contagem falada")
        self.voice_countin_check.setChecked(True)
        self.voice_countin_check.toggled.connect(self.set_countin_voice_enabled)
        self.pad_player = QMediaPlayer(self)
        self.pad_output = QAudioOutput(self)
        self.pad_player.setAudioOutput(self.pad_output)
        self.pad_player.setLoops(QMediaPlayer.Loops.Infinite)
        self.pad_output.setVolume(0.50)
        self.pad_muted = False
        self.pad_active = True
        self.pad_button = QPushButton("Pad ativo")
        self.pad_button.setCheckable(True)
        self.pad_button.setChecked(True)
        self.pad_button.toggled.connect(self.set_pad_active)
        self.pad_volume_slider = QSlider(Qt.Orientation.Horizontal)
        self.pad_volume_slider.setRange(0, 100)
        self.pad_volume_slider.setValue(50)
        self.pad_volume_slider.setFixedWidth(82)
        self.pad_volume_label = QLabel("Pad 50%")
        self.pad_mute_button = QPushButton()
        self.pad_mute_button.setFixedSize(32, 30)
        self.pad_mute_button.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_MediaVolume))
        self.pad_mute_button.setToolTip("Silenciar pad (P)")
        self.pad_volume_slider.valueChanged.connect(self.set_pad_volume)
        self.pad_mute_button.clicked.connect(self.toggle_pad_mute)
        self.chord_current = QLabel("—")
        self.chord_current.setStyleSheet("font-size: 30px; font-weight: 700;")
        self.chord_next_label = QLabel("Próximas:")
        self.chord_next_chips = QHBoxLayout()
        self.chord_next_chips.setSpacing(6)
        self.chord_next_chips.setAlignment(Qt.AlignmentFlag.AlignLeft)
        self.chord_next_container = QWidget()
        self.chord_next_container.setLayout(self.chord_next_chips)
        self.transpose_down = QPushButton("Tom −")
        self.transpose_up = QPushButton("Tom +")
        self.transpose_label = QLabel("Transposição: 0")
        self.transpose_down.clicked.connect(lambda: self.change_transposition(-1))
        self.transpose_up.clicked.connect(lambda: self.change_transposition(1))
        chord_block = QFrame()
        chord_block.setStyleSheet("QFrame { background-color: #1e293b; border-radius: 8px; } QLabel { color: #f8fafc; }")
        chord_layout = QVBoxLayout(chord_block)
        chord_header = QHBoxLayout()
        chord_header.addWidget(self.key_label)
        chord_header.addWidget(self.bpm_label)
        chord_header.addWidget(self.metronome_indicator)
        chord_header.addWidget(self.metronome_volume_label)
        chord_header.addWidget(self.bpm_down)
        chord_header.addWidget(self.metronome_volume_slider)
        chord_header.addWidget(self.bpm_up)
        chord_header.addWidget(self.metronome_mute_button)
        chord_header.addWidget(self.pad_button)
        chord_header.addWidget(self.pad_volume_label)
        chord_header.addWidget(self.pad_volume_slider)
        chord_header.addWidget(self.pad_mute_button)
        chord_header.addStretch()
        chord_header.addWidget(self.transpose_down)
        chord_header.addWidget(self.transpose_label)
        chord_header.addWidget(self.transpose_up)
        chord_layout.addLayout(chord_header)
        chord_layout.addWidget(self.chord_current, alignment=Qt.AlignmentFlag.AlignCenter)
        next_chords_layout = QHBoxLayout()
        next_chords_layout.addWidget(self.chord_next_label)
        next_chords_layout.addWidget(self.chord_next_container, 1)
        chord_layout.addLayout(next_chords_layout)
        self.time_block = QFrame()
        self.time_block.setStyleSheet(
            "QFrame { background-color: #0f172a; border-radius: 8px; }"
            "QLabel { color: #f8fafc; }"
        )
        time_layout = QVBoxLayout(self.time_block)
        time_layout.setContentsMargins(10, 4, 10, 4)
        time_layout.setSpacing(2)
        self.time_block.setMinimumHeight(62)
        self.time_block.setMaximumHeight(76)
        self.elapsed_label = QLabel("0:00")
        self.elapsed_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.elapsed_label.setStyleSheet("font-size: 22px; font-weight: 700;")
        time_marks = QHBoxLayout()
        time_marks.setContentsMargins(0, 0, 0, 0)
        time_marks.setSpacing(2)
        time_marks.addWidget(QLabel("Início\n0:00"))
        time_marks.addStretch()
        self.duration_label = QLabel("Fim\n0:00")
        self.duration_label.setAlignment(Qt.AlignmentFlag.AlignRight)
        time_marks.addWidget(self.duration_label)
        time_layout.addWidget(self.elapsed_label)
        time_layout.addLayout(time_marks)
        self.active_section_index = 0

        self.waveform = WaveformWidget()
        self.waveform.setMinimumHeight(72)
        self.waveform.setMaximumHeight(104)
        self.current_section_card = SectionCard(0)
        self.current_section_card.double_clicked.connect(lambda _=0, card=self.current_section_card: self.player.setPosition(int(card.property('section_start_ms') or 0)))
        self.current_section_card_layout = QVBoxLayout(self.current_section_card)
        self.current_section_card_layout.setContentsMargins(16, 10, 16, 10)
        self.current_section_card.setMinimumHeight(110)
        self.current_section_card.setMaximumHeight(150)
        self.current_section_name = QLabel("Nenhuma seção")
        self.current_section_name.setStyleSheet("font-size: 20px; font-weight: 700; color: white;")
        self.current_section_name.setWordWrap(True)
        self.current_section_time = QLabel("")
        self.current_section_time.setStyleSheet("color: white;")
        self.current_section_card_layout.addWidget(self.current_section_name)
        self.current_section_card_layout.addWidget(self.current_section_time)
        self.next_section_cards_layout = QHBoxLayout()
        self.next_section_cards_layout.setSpacing(8)
        self.next_section_cards_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.section_cards_container = QHBoxLayout()
        self.section_cards_container.setSpacing(10)
        self.section_cards_container.addWidget(self.current_section_card, 2)
        self.section_cards_container.addLayout(self.next_section_cards_layout, 4)
        self.section_cards_widget = QWidget()
        self.section_cards_widget.setLayout(self.section_cards_container)
        self.play = QPushButton()
        self.pause = QPushButton()
        self.stop = QPushButton()
        self.play.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_MediaPlay))
        self.pause.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_MediaPause))
        self.stop.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_MediaStop))
        for button, tooltip in (
            (self.play, "Play"),
            (self.pause, "Pause"),
            (self.stop, "Stop"),
        ):
            button.setToolTip(tooltip)
            button.setFixedSize(36, 32)
        self.previous = QPushButton("← Música")
        self.next = QPushButton("Música →")
        self.volume_label = QLabel("Volume: 0%")
        self.volume_slider = QSlider(Qt.Orientation.Horizontal)
        self.volume_slider.setRange(0, 100)
        self.volume_slider.setValue(0)
        self.mute_button = QPushButton()
        self.mute_button.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_MediaVolumeMuted))
        self.mute_button.setToolTip("Ativar som")
        self.mute_button.setFixedSize(36, 32)
        self.audio_output.setVolume(0.0)
        self.audio_output.setMuted(True)
        self.setlist_combo.currentIndexChanged.connect(self.load_setlist)
        self.repertoire.currentRowChanged.connect(self.select_song)
        self.sections.itemDoubleClicked.connect(
            lambda item: self.player.setPosition(item.data(Qt.ItemDataRole.UserRole))
        )
        self.play.clicked.connect(self.start_playback)
        self.pause.clicked.connect(self.player.pause)
        self.stop.clicked.connect(self.player.stop)
        self.previous.clicked.connect(lambda: self.select_song(max(0, self.current_index - 1)))
        self.next.clicked.connect(lambda: self.select_song(min(len(self.current_songs) - 1, self.current_index + 1)))
        self.volume_slider.valueChanged.connect(self.set_volume)
        self.mute_button.clicked.connect(self.toggle_mute)
        self.metronome_volume_slider.valueChanged.connect(self.set_metronome_volume)
        self.metronome_mute_button.clicked.connect(self.toggle_metronome_mute)
        self.loop_section_button.toggled.connect(self.set_loop_section)
        self.player.positionChanged.connect(self.on_position_changed)
        self.player.playbackStateChanged.connect(self.on_playback_state_changed)
        self.player.durationChanged.connect(self.on_duration_changed)
        self.waveform.position_clicked.connect(self.player.setPosition)
        self.position_timer = QTimer(self)
        self.position_timer.setInterval(100)
        self.position_timer.timeout.connect(lambda: self.on_position_changed(self.player.position()))
        self.marquee_timer = QTimer(self)
        self.marquee_timer.setInterval(350)
        self.marquee_timer.timeout.connect(self.update_marquee)
        self.marquee_timer.start()
        self.space_shortcut = QShortcut(QKeySequence(Qt.Key.Key_Space), self)
        self.space_shortcut.activated.connect(self.toggle_play_pause)
        self.up_shortcut = QShortcut(QKeySequence(Qt.Key.Key_Up), self)
        self.up_shortcut.activated.connect(lambda: self.navigate_section(-1))
        self.down_shortcut = QShortcut(QKeySequence(Qt.Key.Key_Down), self)
        self.down_shortcut.activated.connect(lambda: self.navigate_section(1))
        self.left_shortcut = QShortcut(QKeySequence(Qt.Key.Key_Left), self)
        self.left_shortcut.activated.connect(lambda: self.navigate_song_on_double_press(-1))
        self.right_shortcut = QShortcut(QKeySequence(Qt.Key.Key_Right), self)
        self.right_shortcut.activated.connect(lambda: self.navigate_song_on_double_press(1))
        self.click_shortcut = QShortcut(QKeySequence(Qt.Key.Key_C), self)
        self.click_shortcut.setContext(Qt.ShortcutContext.ApplicationShortcut)
        self.click_shortcut.activated.connect(self.toggle_metronome_mute)
        self.pad_shortcut = QShortcut(QKeySequence(Qt.Key.Key_P), self)
        self.pad_shortcut.setContext(Qt.ShortcutContext.ApplicationShortcut)
        self.pad_shortcut.activated.connect(self.toggle_pad_mute)
        self.remote_action.connect(self.handle_remote_action)
        self.countdown_overlay = CountdownOverlay(self.window())
        self.countdown_overlay.finished.connect(self.finish_countdown)
        top = QHBoxLayout()
        top.addWidget(QLabel("Setlist:"))
        top.addWidget(self.setlist_combo)
        controls = QHBoxLayout()
        for button in (self.previous, self.play, self.pause, self.stop, self.next):
            controls.addWidget(button)
        controls.addWidget(self.mute_button)
        controls.addWidget(self.volume_label)
        controls.addWidget(self.volume_slider, 1)
        controls.addWidget(self.loop_section_button)
        controls.addWidget(self.voice_countin_check)
        side = QVBoxLayout()
        side.addWidget(self.sections)
        layout = QVBoxLayout(self)
        self.main_layout = layout
        layout.addLayout(top)
        layout.addWidget(self.repertoire_toggle)
        layout.addWidget(self.repertoire)
        layout.addWidget(self.current_label)
        layout.addWidget(self.setlist_total_label)
        layout.addWidget(self.remote_label)
        layout.addWidget(self.stage_notes)
        layout.addWidget(self.time_block)
        layout.addWidget(self.waveform)
        layout.addLayout(controls)
        layout.addWidget(chord_block)
        layout.addWidget(self.section_cards_widget)
        layout.addLayout(side)
        self.refresh_setlists()
        self.update_responsive_layout()
        self.remote_server: RemoteControlServer | None = None
        try:
            self.remote_server = RemoteControlServer(self)
        except OSError:
            self.remote_server = None
            self.remote_label.setText("Controle remoto indisponível (porta 8765 ocupada)")

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.update_responsive_layout()

    def update_responsive_layout(self) -> None:
        compact = self.width() <= 450
        self.compact_mode = compact
        self.repertoire_toggle.setVisible(True)
        if compact:
            self.repertoire.setVisible(False)
            self.sections.setFlow(QListWidget.Flow.LeftToRight)
            self.sections.setMaximumHeight(72)
            self.time_block.setMaximumHeight(68)
            self.waveform.setMaximumHeight(82)
            self.volume_label.setVisible(False)
            self.volume_slider.setVisible(False)
            self.current_label.setStyleSheet("font-weight: 700; font-size: 18px;")
        else:
            self.repertoire.setVisible(False)
            self.sections.setFlow(QListWidget.Flow.TopToBottom)
            self.sections.setMaximumHeight(16777215)
            self.time_block.setMaximumHeight(76)
            self.waveform.setMaximumHeight(104)
            self.volume_label.setVisible(True)
            self.volume_slider.setVisible(True)
            self.current_label.setStyleSheet("font-weight: 700; font-size: 16px;")

    def update_marquee(self) -> None:
        text = f"ATUAL: {self.current_title}"
        if self.compact_mode and len(text) > 30:
            self.marquee_offset = (self.marquee_offset + 1) % (len(text) + 5)
            padded = text + "     "
            rotated = (padded * 2)[self.marquee_offset : self.marquee_offset + 30]
            self.current_label.setText(rotated)
        else:
            self.current_label.setText(text)

    def toggle_repertoire(self) -> None:
        visible = self.repertoire.isHidden()
        self.repertoire.setVisible(visible)
        self.repertoire_toggle.setText("Ocultar músicas" if visible else "Músicas")

    def toggle_current_section_pulse(self) -> None:
        if not self.current_sections:
            return
        self.pulse_on = not self.pulse_on
        self.apply_current_section_style()


    def update_section_cards(self) -> None:
        while self.next_section_cards_layout.count():
            item = self.next_section_cards_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        sections = self.current_sections
        if not sections:
            self.current_section_name.setText("Nenhuma seção")
            self.current_section_time.setText("")
            self.current_section_card.setStyleSheet("QFrame { background-color: #475569; border-radius: 8px; } QLabel { color: white; }")
            self.current_section_card.setProperty("section_start_ms", 0)
            return
        position_ms = self.player.position() if hasattr(self, 'player') else 0
        active_index = 0
        for idx, section in enumerate(sections):
            if position_ms >= int(section["start_ms"]):
                active_index = idx
            else:
                break
        self.active_section_index = active_index
        active = sections[active_index]
        color = section_color(active["name"])
        self.current_section_card.setStyleSheet(
            f"QFrame {{ background-color: {color}; border: 3px solid #ffffff; border-radius: 8px; }} QLabel {{ color: white; }}"
        )
        self.current_section_card.setProperty("section_start_ms", int(active["start_ms"]))
        self.current_section_name.setText(active["name"])
        self.current_section_time.setText(f"Início: {format_time(int(active['start_ms']))}")
        for section in sections[active_index + 1 : active_index + 6]:
            card = SectionCard(int(section["start_ms"]))
            card.double_clicked.connect(self.player.setPosition)
            layout_card = QVBoxLayout(card)
            layout_card.setContentsMargins(12, 8, 12, 8)
            card.setMinimumHeight(90)
            card.setMaximumHeight(120)
            name = QLabel(section["name"])
            name.setStyleSheet("font-weight: 600; color: white;")
            name.setWordWrap(True)
            time_lbl = QLabel(f"Início: {format_time(int(section['start_ms']))}")
            time_lbl.setStyleSheet("color: white;")
            layout_card.addWidget(name)
            layout_card.addWidget(time_lbl)
            c = section_color(section["name"])
            card.setStyleSheet(f"QFrame {{ background-color: {c}; border: 1px solid rgba(255,255,255,0.4); border-radius: 8px; }} QLabel {{ color: white; }}")
            self.next_section_cards_layout.addWidget(card)
    def apply_current_section_style(self) -> None:
        try:
            self.update_section_cards()
        except Exception:
            pass
        return

    def set_volume(self, value: int) -> None:
        self.audio_output.setVolume(value / 100)
        self.volume_label.setText(f"Volume: {value}%")
        if value == 0:
            self.audio_output.setMuted(True)
            self.mute_button.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_MediaVolumeMuted))
            self.mute_button.setToolTip("Ativar som")
        elif self.audio_output.isMuted():
            self.audio_output.setMuted(False)
            self.mute_button.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_MediaVolume))
            self.mute_button.setToolTip("Mute")

    def toggle_metronome(self) -> None:
        self.metronome_on = True
        self.metronome_indicator.setStyleSheet(
            "color: #facc15; font-size: 26px; font-weight: 700;"
        )
        QTimer.singleShot(110, self.clear_metronome_beat)

    def clear_metronome_beat(self) -> None:
        self.metronome_on = False
        color = "#64748b" if self.metronome_muted else "#475569"
        self.metronome_indicator.setStyleSheet(f"color: {color}; font-size: 22px;")

    def metronome_tick(self) -> None:
        self.toggle_metronome()
        if not self.metronome_muted and self.metronome_volume > 0:
            sound = self.metronome_sounds[self.metronome_sound_index]
            sound.play()
            self.metronome_sound_index = (self.metronome_sound_index + 1) % len(self.metronome_sounds)

    def start_metronome_clock(self) -> None:
        if not self.current_songs or self.current_index < 0:
            return
        song = self.database.song(int(self.current_songs[self.current_index]["id"]))
        bpm = song["bpm"] if song else None
        if not bpm or bpm <= 0:
            self.stop_metronome_clock()
            return
        self.metronome_timer.setInterval(max(100, int(60000 / float(bpm))))
        if not self.metronome_timer.isActive():
            self.metronome_tick()
            self.metronome_timer.start()

    def stop_metronome_clock(self) -> None:
        self.metronome_timer.stop()
        self.clear_metronome_beat()

    def set_metronome_volume(self, value: int) -> None:
        self.metronome_volume = value
        for sound in self.metronome_sounds:
            sound.setVolume(value / 100)
        self.metronome_volume_label.setText(f"Click {value}%")
        if value == 0 and not self.metronome_muted:
            self.toggle_metronome_mute()

    def toggle_metronome_mute(self) -> None:
        self.metronome_muted = not self.metronome_muted
        for sound in self.metronome_sounds:
            sound.stop()
        self.metronome_mute_button.setIcon(
            self.style().standardIcon(
                QStyle.StandardPixmap.SP_MediaVolumeMuted
                if self.metronome_muted
                else QStyle.StandardPixmap.SP_MediaVolume
            )
        )
        self.metronome_mute_button.setToolTip(
            "Ativar click (C)" if self.metronome_muted else "Silenciar click (C)"
        )
        if not self.metronome_on:
            self.clear_metronome_beat()

    def set_pad_volume(self, value: int) -> None:
        self.pad_output.setVolume(value / 100)
        self.pad_volume_label.setText(f"Pad {value}%")
        if value == 0 and not self.pad_muted:
            self.toggle_pad_mute()

    def toggle_pad_mute(self) -> None:
        self.pad_muted = not self.pad_muted
        self.pad_output.setMuted(self.pad_muted)
        self.pad_mute_button.setIcon(
            self.style().standardIcon(
                QStyle.StandardPixmap.SP_MediaVolumeMuted
                if self.pad_muted
                else QStyle.StandardPixmap.SP_MediaVolume
            )
        )
        self.pad_mute_button.setToolTip(
            "Ativar pad (P)" if self.pad_muted else "Silenciar pad (P)"
        )

    def set_pad_active(self, enabled: bool) -> None:
        self.pad_active = enabled
        self.pad_button.setText("Pad ativo" if enabled else "Pad")
        if enabled:
            self.update_pad_source()
        else:
            self.pad_player.stop()

    def update_pad_source(self) -> None:
        if not self.pad_active or not (self.current_index >= 0 and self.current_songs):
            return
        song = self.database.song(int(self.current_songs[self.current_index]["id"]))
        pad_path = pad_asset_path((song["musical_key"] if song else "") or self.custom_key)
        if not pad_path:
            self.pad_player.stop()
            return
        current_source = self.pad_player.source().toLocalFile()
        if current_source != str(pad_path):
            self.pad_player.setSource(QUrl.fromLocalFile(str(pad_path)))
        if self.pad_player.playbackState() != QMediaPlayer.PlaybackState.PlayingState:
            self.pad_player.play()

    def update_metronome(self) -> None:
        if not self.current_songs or self.current_index < 0:
            self.stop_metronome_clock()
            return
        song = self.database.song(int(self.current_songs[self.current_index]["id"]))
        bpm = song["bpm"] if song else None
        if not bpm or bpm <= 0 or self.player.playbackState() != QMediaPlayer.PlaybackState.PlayingState:
            self.stop_metronome_clock()
            return
        self.start_metronome_clock()

    def refresh_song_metadata(self, song_id: int) -> None:
        if not self.current_songs:
            return
        index = next(
            (index for index, song in enumerate(self.current_songs) if song["id"] == song_id),
            -1,
        )
        if index < 0:
            return
        self.current_songs = self.database.setlist_songs(int(self.setlist_combo.currentData()))
        song = self.database.song(song_id)
        if not song:
            return
        self.remote_bpm = song["bpm"]
        self.bpm_label.setText(f"BPM: {song['bpm'] or '—'}")
        self.duration_label.setText(f"Fim\n{format_time(max(song['duration_ms'], 0))}")
        self.update_metronome()

    def remote_state(self) -> dict[str, Any]:
        return {
            "song": self.remote_song_title,
            "position_ms": self.current_position_ms,
            "section": self.current_section_title,
            "key": self.custom_key or None,
            "bpm": self.remote_bpm,
            "playing": self.remote_playing,
        }

    def on_playback_state_changed(self, state: QMediaPlayer.PlaybackState) -> None:
        self.remote_playing = state == QMediaPlayer.PlaybackState.PlayingState
        if self.remote_playing:
            self.start_metronome_clock()
        else:
            self.stop_metronome_clock()

    def handle_remote_action(self, action: str) -> None:
        actions = {
            "play": self.start_playback,
            "pause": self.player.pause,
            "stop": self.player.stop,
            "next-section": lambda: self.navigate_section(1),
            "previous-section": lambda: self.navigate_section(-1),
            "next-song": lambda: self.select_song(min(len(self.current_songs) - 1, self.current_index + 1)),
            "previous-song": lambda: self.select_song(max(0, self.current_index - 1)),
        }
        callback = actions.get(action)
        if callback is not None:
            callback()

    def toggle_mute(self) -> None:
        muted = not self.audio_output.isMuted()
        self.audio_output.setMuted(muted)
        self.mute_button.setIcon(
            self.style().standardIcon(
                QStyle.StandardPixmap.SP_MediaVolumeMuted if muted else QStyle.StandardPixmap.SP_MediaVolume
            )
        )
        self.mute_button.setToolTip("Ativar som" if muted else "Mute")

    def toggle_play_pause(self) -> None:
        if self.countdown_active:
            return
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
        else:
            self.start_playback()

    def start_playback(self) -> None:
        if self.countdown_active:
            return
        if self.player.position() <= 250:
            self.countdown_active = True
            self.configure_countin_timing()
            self.start_metronome_clock()
            self.countdown_overlay.setParent(self.window())
            self.countdown_overlay.setGeometry(self.window().rect())
            self.countdown_overlay.start()
            self.start_countin_voice()
            return
        self.player.play()

    def finish_countdown(self) -> None:
        self.countdown_active = False
        self.countin_audio_timer.stop()
        self.countin_audio_player.stop()
        self.player.setPosition(0)
        self.player.play()
        self.start_metronome_clock()

    def set_countin_voice_enabled(self, enabled: bool) -> None:
        self.countin_voice_enabled = enabled

    def set_loop_section(self, enabled: bool) -> None:
        self.loop_section = enabled
        self.loop_section_button.setText("Loop ativo" if enabled else "Loop seção")

    def start_countin_voice(self) -> None:
        if not self.countin_voice_enabled:
            return
        self.countin_audio_index = 0
        self.play_next_countin_voice()
        self.countin_audio_timer.start()

    def configure_countin_timing(self) -> None:
        bpm = self.current_song_bpm()
        beat_interval = max(100, int(60000 / bpm)) if bpm and bpm > 0 else 800
        countin_interval = beat_interval * 2
        self.countdown_overlay.set_interval(countin_interval)
        self.countin_audio_timer.setInterval(countin_interval)

    def current_song_bpm(self) -> float | None:
        if not self.current_songs or self.current_index < 0:
            return None
        if self.live_bpm is not None:
            return self.live_bpm
        song = self.database.song(int(self.current_songs[self.current_index]["id"]))
        return float(song["bpm"]) if song and song["bpm"] else None

    def change_live_bpm(self, delta: int) -> None:
        current = self.current_song_bpm()
        if current is None:
            return
        self.live_bpm = max(20.0, min(300.0, current + delta))
        self.remote_bpm = self.live_bpm
        self.bpm_label.setText(f"BPM: {self.live_bpm:g}")
        self.start_metronome_clock()

    def play_next_countin_voice(self) -> None:
        if self.countin_audio_index >= 4:
            self.countin_audio_timer.stop()
            return
        voice_path = application_asset(
            f"Song Sections/Portugese - {self.countin_audio_index + 1}.wav"
        )
        self.countin_audio_player.stop()
        self.countin_audio_player.setSource(QUrl.fromLocalFile(str(voice_path)))
        self.countin_audio_player.play()
        self.countin_audio_index += 1

    def navigate_song_on_double_press(self, direction: int) -> None:
        now = time.monotonic()
        if now - self.last_horizontal_key <= 0.35:
            self.select_song(max(0, min(len(self.current_songs) - 1, self.current_index + direction)))
            self.last_horizontal_key = 0.0
        else:
            self.last_horizontal_key = now

    def navigate_section(self, direction: int) -> None:
        if not self.current_sections:
            return
        position = self.player.position()
        starts = [section["start_ms"] for section in self.current_sections]
        if direction > 0:
            target = next((start for start in starts if start > position + 500), starts[-1])
        else:
            previous = [start for start in starts if start < position - 500]
            target = previous[-1] if previous else starts[0]
        self.player.setPosition(target)
        try:
            self.refresh_sections()
            self.update_section_cards()
        except Exception:
            pass

    def change_transposition(self, steps: int) -> None:
        self.transpose_steps = max(-12, min(12, self.transpose_steps + steps))
        self.transpose_label.setText(f"Transposição: {self.transpose_steps:+d}")
        self.key_label.setText(
            f"Tom: {transpose_chord(self.custom_key or '—', self.transpose_steps)}"
        )
        self.update_chord_display(self.current_position_ms)

    def refresh_setlists(self) -> None:
        current = self.setlist_combo.currentData()
        self.setlist_combo.blockSignals(True)
        self.setlist_combo.clear()
        for row in self.database.setlists():
            self.setlist_combo.addItem(row["name"], row["id"])
        index = self.setlist_combo.findData(current) if current is not None else -1
        self.setlist_combo.setCurrentIndex(index)
        self.setlist_combo.blockSignals(False)
        if index >= 0:
            self.load_setlist()

    def load_setlist(self) -> None:
        if self.setlist_combo.currentData() is None:
            return
        setlist_id = int(self.setlist_combo.currentData())
        if self.performance_run_id is None:
            self.performance_run_id = self.database.start_performance(setlist_id)
            self.performance_started_ms = int(time.monotonic() * 1000)
        self.setlist_total_label.setText(
            f"Duração da setlist: {format_time(self.database.setlist_duration_ms(setlist_id))}"
        )
        selected_song_id = (
            self.current_songs[self.current_index]["id"]
            if 0 <= self.current_index < len(self.current_songs)
            else None
        )
        self.current_songs = self.database.setlist_songs(self.setlist_combo.currentData())
        self.repertoire.clear()
        for song in self.current_songs:
            self.repertoire.addItem(song["title"])
        if self.current_songs:
            new_index = next(
                (index for index, song in enumerate(self.current_songs) if song["id"] == selected_song_id),
                0,
            )
            if self.current_index != new_index or self.performance_event_id is None:
                self.select_song(new_index)
        else:
            self.current_index = -1
            self.remote_song_title = None
            self.remote_bpm = None
            self.current_sections = []
            self.waveform.set_track(1, [])

    def closeEvent(self, event) -> None:
        if self.remote_server is not None:
            self.remote_server.close()
        self.pad_player.stop()
        if self.performance_event_id is not None:
            elapsed = max(0, int(time.monotonic() * 1000) - self.performance_event_started_ms)
            self.database.finish_performance_event(self.performance_event_id, elapsed)
        if self.performance_run_id is not None:
            elapsed = max(0, int(time.monotonic() * 1000) - self.performance_started_ms)
            self.database.finish_performance(self.performance_run_id, elapsed)
        super().closeEvent(event)

    def select_song(self, index: int) -> None:
        if index < 0 or index >= len(self.current_songs):
            return
        self.current_index = index
        song = self.current_songs[index]
        if self.performance_event_id is not None:
            elapsed = max(0, int(time.monotonic() * 1000) - self.performance_event_started_ms)
            self.database.finish_performance_event(self.performance_event_id, elapsed)
            self.performance_event_id = None
        if self.performance_run_id is not None:
            self.performance_event_id = self.database.start_performance_event(
                self.performance_run_id, int(song["id"])
            )
            self.performance_event_started_ms = int(time.monotonic() * 1000)
        self.remote_song_title = song["title"]
        self.remote_bpm = song["bpm"]
        self.live_bpm = float(song["bpm"]) if song["bpm"] else None
        self.player.stop()
        audio_path = str(song["file_path"] or "")
        if audio_path.startswith(("youtube://", "created://")) or not Path(audio_path).is_file():
            self.player.setSource(QUrl())
        else:
            self.player.setSource(QUrl.fromLocalFile(audio_path))
        self.current_sections = self.database.sections(song["id"])
        self.current_chords = self.database.song_chords(song["id"])
        self.stage_notes.setText(f"Notas: {song['stage_notes'] or '—'}")
        self.original_key = song["original_key"] or song["musical_key"] or ""
        self.custom_key = song["musical_key"] or self.original_key
        self.song_key_delta = key_delta(self.original_key, self.custom_key)
        self.update_pad_source()
        self.transpose_steps = 0
        self.transpose_label.setText("Transposição: 0")
        self.key_label.setText(f"Tom: {self.custom_key or '—'}")
        self.bpm_label.setText(f"BPM: {self.live_bpm:g}" if self.live_bpm else "BPM: —")
        self.update_metronome()
        self.waveform.set_track(
            max(song["duration_ms"], 1),
            [(row["name"], row["start_ms"]) for row in self.current_sections],
        )
        self.waveform.set_position(0)
        self.player.setPosition(0)
        self.current_position_ms = 0
        self.sections.clear()
        for row_index in range(len(self.current_songs)):
            item = self.repertoire.item(row_index)
            font = QFont(item.font())
            font.setBold(row_index == index)
            item.setFont(font)
        for section in self.current_sections:
            item = QListWidgetItem(f"● {section['name']}  ({section['start_ms'] / 1000:.1f}s)")
            item.setData(Qt.ItemDataRole.UserRole, section["start_ms"])
            item.setForeground(QColor(section_color(section["name"])))
            self.sections.addItem(item)
        self.position_timer.start()
        self.current_title = song["title"]
        self.marquee_offset = 0
        self.update_marquee()
        self.duration_label.setText(f"Fim\n{format_time(max(song['duration_ms'], 0))}")
        self.elapsed_label.setText("0:00")
        self.active_section_index = 0
        try:
            self.update_section_cards()
        except Exception:
            pass

    def on_position_changed(self, position_ms: int) -> None:
        self.current_position_ms = position_ms
        self.waveform.set_position(position_ms)
        self.elapsed_label.setText(format_time(position_ms))
        self.update_chord_display(position_ms)
        if self.current_index >= 0:
            duration_ms = max(
                self.player.duration(),
                self.current_songs[self.current_index]["duration_ms"],
                0,
            )
            self.duration_label.setText(f"Fim\n{format_time(duration_ms)}")
        if self.current_sections and self.loop_section:
            next_start = next(
                (
                    section["start_ms"]
                    for section in self.current_sections[self.active_section_index + 1 :]
                    if section["start_ms"] > position_ms
                ),
                duration_ms,
            )
            if position_ms >= next_start - 40:
                self.player.setPosition(self.current_sections[self.active_section_index]["start_ms"])
                return
        next_section = next(
            (
                section
                for section in self.current_sections
                if section["start_ms"] > position_ms
            ),
            None,
        )
        self.section_alert = bool(next_section and 0 <= next_section["start_ms"] - position_ms <= 4000)
        self.apply_current_section_style()
        if self.current_index < 0:
            return
        sections = self.current_sections
        active_index = 0
        for index, section in enumerate(sections):
            if position_ms >= section["start_ms"]:
                active_index = index
            else:
                break
        self.sections.setCurrentRow(active_index if sections else -1)
        if self.active_section_index != active_index:
            self.active_section_index = active_index
            try:
                self.update_section_cards()
            except Exception:
                pass
        else:
            try:
                self.update_section_cards()
            except Exception:
                pass

    def on_duration_changed(self, value: int) -> None:
        if self.current_index < 0 or value <= 0:
            return
        song_id = int(self.current_songs[self.current_index]["id"])
        self.database.update_song_duration(song_id, value)
        self.current_songs = self.database.setlist_songs(int(self.setlist_combo.currentData()))
        self.setlist_total_label.setText(
            f"Duração da setlist: {format_time(self.database.setlist_duration_ms(int(self.setlist_combo.currentData())))}"
        )
        self.waveform.set_track(value, self.waveform.markers)
        self.duration_label.setText(f"Fim\n{format_time(value)}")

    def update_chord_display(self, position_ms: int) -> None:
        if not self.current_chords:
            self.chord_current.setText("Cifras não disponíveis")
            self.chord_next_label.setText("Use a aba Marcadores para informar BPM/tom ou buscar cifras.")
            self.clear_chord_chips()
            return
        active_index = 0
        for index, chord in enumerate(self.current_chords):
            if position_ms >= chord["start_seconds"] * 1000:
                active_index = index
            else:
                break
        active = self.current_chords[active_index]
        current = transpose_chord(active["note_fmt"], self.song_key_delta + self.transpose_steps)
        next_notes = [
            transpose_chord(chord["note_fmt"], self.song_key_delta + self.transpose_steps)
            for chord in self.current_chords[active_index + 1: active_index + 5]
        ]
        self.chord_current.setText(current)
        self.chord_next_label.setText("Próximas:")
        self.clear_chord_chips()
        for note in next_notes or ["—"]:
            chip = QLabel(note)
            chip.setAlignment(Qt.AlignmentFlag.AlignCenter)
            chip.setStyleSheet(
                "QLabel { background-color: #334155; color: #f8fafc; "
                "border: 1px solid #64748b; border-radius: 8px; "
                "padding: 4px 9px; font-size: 15px; font-weight: 600; }"
            )
            self.chord_next_chips.addWidget(chip)

    def clear_chord_chips(self) -> None:
        while self.chord_next_chips.count():
            item = self.chord_next_chips.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    def create_section_card(self, section: sqlite3.Row, current: bool = False) -> QFrame:
        card = SectionCard(section["start_ms"])
        card.double_clicked.connect(self.player.setPosition)
        color = section_color(section["name"])
        card.setStyleSheet(
            f"QFrame {{ background-color: {color}; border-radius: 8px; }}"
            "QLabel { color: white; }"
        )
        layout = QVBoxLayout(card)
        layout.setContentsMargins(12 if current else 8, 10 if current else 7, 12 if current else 8, 10 if current else 7)
        card.setMinimumHeight(150 if current else 82)
        card.setMaximumHeight(150 if current else 82)
        name = QLabel(section["name"])
        name.setStyleSheet("font-size: 22px; font-weight: 700;" if current else "font-size: 14px; font-weight: 600;")
        time = QLabel(f"{section['start_ms'] / 1000:.1f}s")
        time.setStyleSheet("font-size: 13px;" if current else "font-size: 11px;")
        layout.addWidget(name)
        layout.addWidget(time)
        return card

        if not sections:
            self.active_section_index = 0
            self.current_section_title = "Nenhuma seção definida"
            self.apply_current_section_style()
            return
        active_index = max(0, min(active_index, len(sections) - 1))
        active = sections[active_index]
        self.active_section_index = active_index
        color = section_color(active["name"])
        self.apply_current_section_style()
        self.current_section_title = active["name"]
        pass


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Live Setlists")
        icon_path = application_asset("app.svg")
        if icon_path.exists():
            self.setWindowIcon(QIcon(str(icon_path)))
        self.setMinimumSize(1024, 600)
        screen = QGuiApplication.primaryScreen()
        available_geometry = screen.availableGeometry() if screen else None
        if available_geometry:
            default_width = max(320, available_geometry.width() // 2)
            default_height = max(480, int(available_geometry.height() * 0.8))
            self.resize(default_width, default_height)
        else:
            self.resize(480, 700)
        self.database = Database()
        self.sync_server: SyncServer | None = None
        self.sync_error = ""
        try:
            sync_ip = os.getenv("LIVE_SETLISTS_SYNC_IP") or local_ip_address()
            self.sync_server = SyncServer(
                DATABASE_PATH,
                APP_DIR,
                desktop_name=socket.gethostname(),
                ip_address=sync_ip,
            )
        except OSError as error:
            self.sync_error = str(error)
        self.search = SearchPage(self.database)
        self.library = LibraryPage(self.database)
        self.editor = SongEditorPage(self.database)
        self.setlists = SetlistPage(self.database)
        self.sync = SyncPage(self.database)
        self.live = LivePage(self.database)
        self.fullscreen_shortcut = QShortcut(QKeySequence(Qt.Key.Key_F11), self)
        self.fullscreen_shortcut.setContext(Qt.ShortcutContext.ApplicationShortcut)
        self.fullscreen_shortcut.activated.connect(self.toggle_fullscreen)
        self.fullscreen = False
        self.library.song_selected.connect(self.editor.load_song)
        self.library.navigate_to_editor.connect(self.go_to_editor_tab)  # <--- ADICIONADO
        self.library.sync_requested.connect(self.open_sync_dialog)
        self.sync.sync_requested.connect(self.open_sync_dialog)
        self.editor.metadata_saved.connect(self.live.refresh_song_metadata)
        self.search.song_downloaded.connect(self.on_songs_downloaded)
        self.setlists.setlist_changed.connect(self.on_setlists_changed)
        self.setlists.open_live_requested.connect(self.go_to_live_tab)
        tabs = ResponsiveTabWidget()
        tabs.addTab(self.search, "Buscar e baixar")
        tabs.addTab(self.library, "Biblioteca")
        tabs.addTab(self.editor, "Marcadores")
        tabs.addTab(self.setlists, "Setlists")
        tabs.addTab(self.sync, "Sincronização")
        tabs.addTab(self.live, "Ao vivo")
        tabs.tabBar().setUsesScrollButtons(True)
        tabs.tabBar().setExpanding(False)
        tabs.tabBar().setElideMode(Qt.TextElideMode.ElideRight)
        self.setCentralWidget(tabs)
        self.centralWidget().setMinimumSize(1024, 600)
        self.live.countdown_overlay.setParent(self)
        self.live.countdown_overlay.setGeometry(self.rect())
        # Abre o perfil dedicado para autenticação do Chordify ao iniciar.
        QTimer.singleShot(1200, self.open_chordify_login_on_startup)

    def go_to_live_tab(self) -> None:
        tabs = self.centralWidget()
        for i in range(tabs.count()):
            if tabs.widget(i) == self.live:
                tabs.setCurrentIndex(i)
                break

    def open_chordify_login_on_startup(self) -> None:
        if os.getenv("LIVE_SETLISTS_SKIP_CHORDIFY_LOGIN", "0").lower() in {"1", "true", "yes"}:
            return
        try:
            open_chordify_login()
        except Exception as error:
            # Não impede a inicialização do Live Setlists se o Chrome não estiver disponível.
            self.statusBar().showMessage(f"Login Chordify não aberto: {error}", 12000)

    def open_sync_dialog(self) -> None:
        if self.sync_server is None:
            QMessageBox.warning(
                self,
                "Sincronização indisponível",
                f"Não foi possível iniciar o servidor de sincronização.\n{self.sync_error}",
            )
            return
        SyncDialog(self.sync_server, self).exec()

    def on_songs_removed(self, song_ids: list[int]) -> None:
        if self.editor.song_id in song_ids:
            self.editor.clear_song()
        self.setlists.refresh()
        self.live.refresh_setlists()

    def on_songs_downloaded(self) -> None:
        self.database.scan_downloads()
        self.library.reload()

    def go_to_editor_tab(self, song_id: int) -> None:
        tabs = self.centralWidget()
        for i in range(tabs.count()):
            if tabs.widget(i) == self.editor:
                tabs.setCurrentIndex(i)
                break
        self.editor.load_song(song_id)

    def on_setlists_changed(self) -> None:
        self.sync.refresh()
        self.live.refresh_setlists()

    def closeEvent(self, event) -> None:
        if self.sync_server is not None:
            self.sync_server.close()
        super().closeEvent(event)

    def toggle_fullscreen(self) -> None:
        self.fullscreen = not self.fullscreen
        if self.fullscreen:
            self.showFullScreen()
        else:
            self.showNormal()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.live.countdown_overlay.setGeometry(self.rect())

    def minimumSizeHint(self) -> QSize:
        return QSize(0, 0)


def main() -> int:
    application = QApplication(sys.argv)
    application.setStyle("Fusion")
    application.setStyleSheet(
        """
        QWidget { background-color: #111214; color: #f4f4f5; font-size: 12px; }
        QMainWindow { background: #111214; }
        QTabWidget::pane { border: 1px solid #303238; background: #141519; border-radius: 8px; top: -1px; }
        QTabBar::tab { background: #191b20; color: #a1a1aa; padding: 10px 16px; border: 1px solid #303238; border-bottom: none; border-top-left-radius: 8px; border-top-right-radius: 8px; margin-right: 3px; }
        QTabBar::tab:selected { background: #292c33; color: #fafafa; font-weight: 600; }
        QLineEdit, QComboBox, QSpinBox, QPlainTextEdit, QTextEdit { background: #1b1d22; border: 1px solid #3c4049; border-radius: 7px; padding: 7px 10px; color: #fafafa; selection-background-color: #365b50; }
        QPushButton { background: #292c33; border: 1px solid #414550; border-radius: 7px; padding: 7px 13px; color: #fafafa; }
        QPushButton:hover { background: #373b45; border-color: #626875; }
        QPushButton:disabled { color: #71717a; background: #202126; border-color: #303238; }
        QScrollArea { border: none; background: transparent; }
        QCheckBox { spacing: 8px; }
        QCheckBox::indicator { width: 18px; height: 18px; }
        QCheckBox::indicator:unchecked { background: #24262c; border: 2px solid #858995; border-radius: 4px; }
        QCheckBox::indicator:checked { background: #16a34a; border: 2px solid #4ade80; border-radius: 4px; }
        QMenu { background: #202229; border: 1px solid #414550; padding: 5px; }
        QMenu::item { padding: 7px 24px; border-radius: 4px; }
        QMenu::item:selected { background: #343842; }
        """
    )
    window = MainWindow()
    window.show()
    return application.exec()


if __name__ == "__main__":
    raise SystemExit(main())
