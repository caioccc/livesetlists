from __future__ import annotations

import sqlite3
import sys
import os
import time
import datetime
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
    from .common import application_asset, section_color, format_time, build_default_thumbnail, song_thumbnail_pixmap, local_ip_address, ensure_check_icon, icon_button, make_icon, set_search_icon
    from .live_page import LivePage
except ImportError:
    from common import application_asset, section_color, format_time, build_default_thumbnail, song_thumbnail_pixmap, local_ip_address, ensure_check_icon, icon_button, make_icon, set_search_icon
    from live_page import LivePage

try:
    from .sync_server import SyncServer
    from .sync_page import SyncPage, SyncTabBadge
except ImportError:
    from sync_server import SyncServer
    from sync_page import SyncPage, SyncTabBadge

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


def sync_id_for_file(file_path: str) -> str:
    name = Path(file_path).name.strip().casefold()
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"live-setlists:{name}"))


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
        if "updated_at" not in setlist_columns:
            self.connection.execute("ALTER TABLE setlists ADD COLUMN updated_at TEXT")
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

    @staticmethod
    def _now_iso() -> str:
        return datetime.datetime.now().astimezone().isoformat(timespec="seconds")

    def _touch_setlist(self, setlist_id: int) -> None:
        self.connection.execute(
            "UPDATE setlists SET updated_at = ? WHERE id = ?", (self._now_iso(), setlist_id)
        )

    def setlist_sync_stats(self) -> list[dict[str, Any]]:
        selected = self.synchronized_setlist_ids()
        members: dict[int, list[sqlite3.Row]] = {}
        member_rows = self.connection.execute(
            """
            SELECT ss.setlist_id, s.duration_ms, s.file_path
            FROM setlist_songs ss JOIN songs s ON s.id = ss.song_id
            """
        ).fetchall()
        for row in member_rows:
            members.setdefault(int(row["setlist_id"]), []).append(row)
        stats: list[dict[str, Any]] = []
        for row in self.setlists():
            setlist_id = int(row["id"])
            songs = members.get(setlist_id, [])
            ready = 0
            mtimes: list[float] = []
            for song in songs:
                path = Path(song["file_path"] or "")
                if path.is_file():
                    ready += 1
                    try:
                        mtimes.append(path.stat().st_mtime)
                    except OSError:
                        pass
            updated_at = row["updated_at"] or (max(mtimes) if mtimes else None)
            stats.append(
                {
                    "id": setlist_id,
                    "name": row["name"],
                    "selected": setlist_id in selected,
                    "song_count": len(songs),
                    "duration_ms": sum(int(song["duration_ms"] or 0) for song in songs),
                    "mp3_ready": ready,
                    "mp3_missing": len(songs) - ready,
                    "updated_at": updated_at,
                }
            )
        return stats

    def sync_summary(self) -> dict[str, Any]:
        stats = self.setlist_sync_stats()
        chosen_count = sum(1 for item in stats if item["selected"])
        song_rows = self.connection.execute(
            """
            SELECT DISTINCT s.id, s.title, s.file_path
            FROM songs s
            JOIN setlist_songs members ON members.song_id = s.id
            JOIN sync_setlists selected ON selected.setlist_id = members.setlist_id
            ORDER BY s.title COLLATE NOCASE
            """
        ).fetchall()
        missing_titles: list[str] = []
        ready = 0
        for row in song_rows:
            if Path(row["file_path"] or "").is_file():
                ready += 1
            else:
                missing_titles.append(row["title"])
        song_ids = [int(row["id"]) for row in song_rows]
        chords = 0
        markers = 0
        if song_ids:
            placeholders = ",".join("?" for _ in song_ids)
            chords = int(
                self.connection.execute(
                    f"SELECT COUNT(*) FROM song_chords WHERE song_id IN ({placeholders})", song_ids
                ).fetchone()[0]
            )
            markers = int(
                self.connection.execute(
                    f"SELECT COUNT(*) FROM sections WHERE song_id IN ({placeholders})", song_ids
                ).fetchone()[0]
            )
        return {
            "setlists": chosen_count,
            "total_setlists": len(stats),
            "songs": len(song_rows),
            "mp3_ready": ready,
            "mp3_missing": len(missing_titles),
            "missing_titles": missing_titles,
            "chords": chords,
            "markers": markers,
        }

    def create_setlist(self, name: str) -> int:
        cursor = self.connection.execute(
            "INSERT INTO setlists (name, sync_id, updated_at) VALUES (?, ?, ?)",
            (name, str(uuid.uuid4()), self._now_iso()),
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
        self._touch_setlist(setlist_id)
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
        self._touch_setlist(setlist_id)
        self.connection.commit()

    def remove_from_setlist(self, setlist_id: int, song_id: int) -> None:
        self.connection.execute(
            "DELETE FROM setlist_songs WHERE setlist_id = ? AND song_id = ?", (setlist_id, song_id)
        )
        self._touch_setlist(setlist_id)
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
        self._touch_setlist(setlist_id)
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
                title_label = item.get("title") or video_id
                self.progress.emit({
                    "status": "Obtendo informações e thumbnail do YouTube...",
                    "song_title": title_label,
                    "completed": index,
                    "total": total,
                })
                item["thumbnail_path"] = self._download_thumbnail(item)
                item["audio_path"] = None
                item["audio_error"] = None
                if self.download_mp3:
                    self.progress.emit({
                        "status": "Baixando MP3...",
                        "song_title": title_label,
                        "completed": index,
                        "total": total,
                    })
                    try:
                        item["audio_path"] = self._download_audio(item)
                        if not item["audio_path"]:
                            item["audio_error"] = "O yt-dlp não retornou um arquivo MP3."
                    except Exception as exc:
                        item["audio_error"] = str(exc)
                self.progress.emit({
                    "status": "Consultando cifras, tom e BPM no Chordify...",
                    "song_title": title_label,
                    "completed": index,
                    "total": total,
                })
                try:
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


class BatchProcessingOverlay(QFrame):
    """Overlay escurecido com loader centralizado para aguardar o processamento em lote."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet("QFrame { background-color: rgba(4, 6, 10, 0.78); }")
        self.hide()

        outer = QVBoxLayout(self)
        outer.setAlignment(Qt.AlignmentFlag.AlignCenter)

        card = QFrame()
        card.setObjectName("BatchLoaderCard")
        card.setFixedWidth(480)
        card.setStyleSheet(
            "QFrame#BatchLoaderCard {"
            "  background-color: #16181d;"
            "  border: 1px solid #00BFA5;"
            "  border-radius: 12px;"
            "}"
            "QFrame#BatchLoaderCard QLabel {"
            "  background: transparent;"
            "  border: none;"
            "}"
        )
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(24, 22, 24, 22)
        card_layout.setSpacing(10)

        self.title_label = QLabel("Processando músicas...")
        self.title_label.setStyleSheet("color: #f8fafc; font-size: 16px; font-weight: 700;")

        self.song_label = QLabel("Preparando fila...")
        self.song_label.setStyleSheet("color: #00BFA5; font-size: 12px; font-weight: 600;")
        self.song_label.setWordWrap(True)

        self.step_label = QLabel("YouTube • Thumbnail • Chordify")
        self.step_label.setStyleSheet("color: #a1a1aa; font-size: 12px;")
        self.step_label.setWordWrap(True)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(True)
        self.progress_bar.setStyleSheet(
            "QProgressBar {"
            "  background-color: #23262e;"
            "  border: 1px solid #343842;"
            "  border-radius: 6px;"
            "  height: 20px;"
            "  text-align: center;"
            "  color: #f8fafc;"
            "  font-weight: 600;"
            "}"
            "QProgressBar::chunk {"
            "  background-color: #00BFA5;"
            "  border-radius: 5px;"
            "}"
        )

        self.hint_label = QLabel("Aguarde a conclusão de todas as músicas antes de continuar.")
        self.hint_label.setStyleSheet("color: #71717a; font-size: 11px;")

        card_layout.addWidget(self.title_label)
        card_layout.addWidget(self.song_label)
        card_layout.addWidget(self.step_label)
        card_layout.addWidget(self.progress_bar)
        card_layout.addWidget(self.hint_label)
        outer.addWidget(card)

    def start_batch(self, total: int, download_mp3: bool) -> None:
        self.title_label.setText(f"Processando músicas (0 de {total})")
        self.song_label.setText("Iniciando fila...")
        self.step_label.setText(
            "Obtendo metadados, thumbnail, MP3 e cifras/tom/BPM no Chordify"
            if download_mp3
            else "Obtendo metadados, thumbnail e cifras/tom/BPM no Chordify"
        )
        self.progress_bar.setMaximum(max(total, 1))
        self.progress_bar.setValue(0)
        self.show()
        self.raise_()

    def update_status(self, status: dict[str, Any]) -> None:
        total = max(int(status.get("total") or 1), 1)
        completed = int(status.get("completed") or 0)
        song_title = str(status.get("song_title") or "")
        step_text = str(status.get("status") or "Processando...")
        self.progress_bar.setMaximum(total)
        self.progress_bar.setValue(min(completed, total))
        self.title_label.setText(f"Processando músicas ({min(completed + 1, total)} de {total})")
        if song_title:
            self.song_label.setText(song_title)
        self.step_label.setText(step_text)
        self.raise_()


class SearchPage(QWidget):
    song_downloaded = Signal()

    def __init__(self, database: Database) -> None:
        super().__init__()
        self.database = database
        self.results: list[dict[str, Any]] = []
        self.selected_queue: dict[str, dict[str, Any]] = {}
        self.result_checkboxes: dict[str, tuple[QFrame, QCheckBox]] = {}
        self.search_thread: QThread | None = None
        self.download_thread: QThread | None = None
        self.search_worker: SearchWorker | None = None
        self.download_worker: DownloadWorker | None = None
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Artista, música ou gênero")
        set_search_icon(self.search_input)
        self.search_button = QPushButton("Buscar")
        self.search_button.setStyleSheet(
            "QPushButton { background-color: #00BFA5; color: #09090b; font-weight: 700; border: none; border-radius: 7px; padding: 8px 16px; }"
            "QPushButton:hover { background-color: #14d4b8; }"
            "QPushButton:disabled { background-color: #27272a; color: #71717a; }"
        )
        self.download_button = QPushButton("Baixar selecionadas (0)")
        self.download_button.setStyleSheet(
            "QPushButton { background-color: #00BFA5; color: #09090b; font-weight: 700; border: none; border-radius: 8px; padding: 10px 14px; }"
            "QPushButton:hover { background-color: #14d4b8; }"
            "QPushButton:disabled { background-color: #27272a; color: #71717a; }"
        )
        self.clear_queue_button = QPushButton("Limpar lista")
        self.clear_queue_button.setStyleSheet(
            "QPushButton { background: transparent; color: #a1a1aa; border: 1px solid #303238; border-radius: 7px; padding: 6px 10px; }"
            "QPushButton:hover { color: #f8fafc; border-color: #71717a; }"
        )
        self.download_mp3_switch = QCheckBox("Baixar MP3")
        self.download_mp3_switch.setChecked(False)
        self.download_mp3_switch.setStyleSheet(
            "QCheckBox { spacing: 10px; font-size: 13px; padding: 6px; } "
            "QCheckBox::indicator { width: 22px; height: 22px; } "
            "QCheckBox::indicator:unchecked { background: #27272a; border: 2px solid #71717a; border-radius: 5px; } "
            "QCheckBox::indicator:checked { background: #16a34a; border: 2px solid #22c55e; border-radius: 5px; }"
        )
        self.status_label = QLabel("Busque no YouTube; os dados do Chordify serão consultados ao adicionar.")
        self.status_label.setWordWrap(True)

        self.cards = QVBoxLayout()
        self.cards.setAlignment(Qt.AlignmentFlag.AlignTop)
        content = QWidget()
        content.setLayout(self.cards)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(content)

        # Painel esquerdo (busca + resultados)
        left_panel = QWidget()
        left_layout = QVBoxLayout(left_panel)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(8)
        top = QHBoxLayout()
        top.addWidget(self.search_input)
        top.addWidget(self.search_button)
        left_layout.addLayout(top)
        left_layout.addWidget(self.status_label)
        left_layout.addWidget(scroll, 1)

        # Sidebar direita (selecionadas)
        sidebar = QFrame()
        sidebar.setObjectName("SelectedSongsSidebar")
        sidebar.setMinimumWidth(310)
        sidebar.setMaximumWidth(380)
        sidebar.setStyleSheet(
            "QFrame#SelectedSongsSidebar { background: #16181d; border: 1px solid #2c2f38; border-radius: 10px; }"
            "QFrame#SelectedSongsSidebar QLabel { background: transparent; border: none; }"
        )
        sidebar_layout = QVBoxLayout(sidebar)
        sidebar_layout.setContentsMargins(12, 12, 12, 12)
        sidebar_layout.setSpacing(8)

        sidebar_header = QHBoxLayout()
        self.selected_title_label = QLabel("Selecionadas (0)")
        self.selected_title_label.setStyleSheet("font-size: 14px; font-weight: 700; color: #f8fafc;")
        sidebar_header.addWidget(self.selected_title_label)
        sidebar_header.addStretch()
        sidebar_header.addWidget(self.clear_queue_button)
        sidebar_layout.addLayout(sidebar_header)

        self.selected_cards_layout = QVBoxLayout()
        self.selected_cards_layout.setSpacing(6)
        self.selected_cards_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        selected_content = QWidget()
        selected_content.setStyleSheet("background: transparent;")
        selected_content.setLayout(self.selected_cards_layout)
        selected_scroll = QScrollArea()
        selected_scroll.setWidgetResizable(True)
        selected_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        selected_scroll.setWidget(selected_content)
        sidebar_layout.addWidget(selected_scroll, 1)

        sidebar_footer = QVBoxLayout()
        sidebar_footer.setSpacing(6)
        sidebar_footer.addWidget(self.download_mp3_switch)
        sidebar_footer.addWidget(self.download_button)
        sidebar_layout.addLayout(sidebar_footer)

        # Layout principal dividido
        split_layout = QHBoxLayout()
        split_layout.setSpacing(12)
        split_layout.addWidget(left_panel, 3)
        split_layout.addWidget(sidebar, 1)

        layout = QVBoxLayout(self)
        layout.addLayout(split_layout, 1)

        self.search_button.clicked.connect(self.search)
        self.search_input.returnPressed.connect(self.search)
        self.download_button.clicked.connect(self.download_selected)
        self.clear_queue_button.clicked.connect(self.clear_selected_queue)
        self.download_button.setEnabled(False)
        self.clear_queue_button.setEnabled(False)
        self.update_selection_ui()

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
        self.result_checkboxes.clear()
        while self.cards.count():
            item = self.cards.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

    def show_results(self, items: list[dict[str, Any]]) -> None:
        self.results = items
        for item in items:
            video_id = str(item["id"])
            card = QFrame()
            card.setObjectName("SearchResultCard")
            card.setCursor(Qt.CursorShape.PointingHandCursor)
            card.setStyleSheet(
                "QFrame#SearchResultCard { background: #1c1c20; border: 1px solid #34343b; border-radius: 10px; } "
                "QFrame#SearchResultCard:hover { border: 1px solid #71717a; } "
                "QFrame#SearchResultCard[selected=\"true\"] { background: #202b28; border: 1px solid #22a06b; }"
            )
            row = QHBoxLayout(card)
            row.setContentsMargins(12, 10, 12, 10)
            checkbox = QCheckBox()
            checkbox.setProperty("video_id", video_id)
            checkbox.setFixedSize(30, 34)
            checkbox.setStyleSheet(
                "QCheckBox { spacing: 0; } QCheckBox::indicator { width: 22px; height: 22px; } "
                "QCheckBox::indicator:unchecked { background: #27272a; border: 2px solid #a1a1aa; border-radius: 5px; } "
                "QCheckBox::indicator:checked { background: #16a34a; border: 2px solid #4ade80; border-radius: 5px; }"
            )
            thumbnail = QLabel()
            thumbnail.setFixedSize(160, 90)
            thumbnail.setScaledContents(True)
            thumbnail.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            try:
                image = requests.get(item.get("thumbnail", ""), timeout=10, headers={"User-Agent": "Mozilla/5.0"})
                image.raise_for_status()
                pixmap = QPixmap()
                pixmap.loadFromData(image.content)
                if not pixmap.isNull():
                    thumbnail.setPixmap(pixmap)
            except requests.RequestException:
                thumbnail.setPixmap(build_default_thumbnail(item.get("title", ""), 160, 90))
            text = QVBoxLayout()
            title = QLabel(item.get("title", "Sem título"))
            title.setWordWrap(True)
            title.setStyleSheet("font-size: 13px; font-weight: 600; color: #fafafa;")
            channel = QLabel(f"{item.get('channel', 'Canal desconhecido')} · {self.format_duration(item.get('duration'))}")
            channel.setStyleSheet("color: #a1a1aa;")
            url_label = QLabel("YouTube · será consultado no Chordify ao adicionar")
            url_label.setStyleSheet("color: #71717a; font-size: 10px;")
            text.addWidget(title)
            text.addWidget(channel)
            text.addStretch()
            text.addWidget(url_label)
            row.addWidget(checkbox)
            row.addWidget(thumbnail)
            row.addLayout(text, 1)

            is_already_selected = video_id in self.selected_queue
            checkbox.setChecked(is_already_selected)
            card.setProperty("selected", is_already_selected)
            self.result_checkboxes[video_id] = (card, checkbox)
            checkbox.toggled.connect(
                lambda checked, vid=video_id, payload=item, c=card: self._on_result_toggled(vid, payload, checked, c)
            )

            def toggle_card(event, cb=checkbox, selected_card=card):
                if event.button() == Qt.MouseButton.LeftButton:
                    cb.setChecked(not cb.isChecked())
                    selected_card.setProperty("selected", cb.isChecked())
                    selected_card.style().unpolish(selected_card)
                    selected_card.style().polish(selected_card)

            card.mousePressEvent = toggle_card
            self.cards.addWidget(card)
        self.update_selection_ui()
        self.status_label.setText(f"{len(items)} resultados encontrados. Clique na linha ou na caixa para selecionar.")

    def _on_result_toggled(self, video_id: str, item: dict[str, Any], checked: bool, card: QFrame) -> None:
        card.setProperty("selected", checked)
        card.style().unpolish(card)
        card.style().polish(card)
        if checked:
            self.selected_queue[video_id] = dict(item)
        else:
            self.selected_queue.pop(video_id, None)
        self._rebuild_selected_sidebar()
        self.update_selection_ui()

    def remove_from_queue(self, video_id: str) -> None:
        self.selected_queue.pop(video_id, None)
        pair = self.result_checkboxes.get(video_id)
        if pair:
            card, checkbox = pair
            checkbox.blockSignals(True)
            checkbox.setChecked(False)
            checkbox.blockSignals(False)
            card.setProperty("selected", False)
            card.style().unpolish(card)
            card.style().polish(card)
        self._rebuild_selected_sidebar()
        self.update_selection_ui()

    def clear_selected_queue(self) -> None:
        self.selected_queue.clear()
        for card, checkbox in self.result_checkboxes.values():
            checkbox.blockSignals(True)
            checkbox.setChecked(False)
            checkbox.blockSignals(False)
            card.setProperty("selected", False)
            card.style().unpolish(card)
            card.style().polish(card)
        self._rebuild_selected_sidebar()
        self.update_selection_ui()

    def _rebuild_selected_sidebar(self) -> None:
        while self.selected_cards_layout.count():
            item = self.selected_cards_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        if not self.selected_queue:
            empty = QLabel("Busque e clique nas músicas para montar a fila de diferentes artistas.")
            empty.setStyleSheet("color: #71717a; font-size: 12px; padding: 12px 4px;")
            empty.setWordWrap(True)
            self.selected_cards_layout.addWidget(empty)
            return
        for video_id, item in self.selected_queue.items():
            row_card = QFrame()
            row_card.setStyleSheet(
                "QFrame { background: #20232b; border: 1px solid #323642; border-radius: 8px; } "
                "QLabel { background: transparent; border: none; }"
            )
            hbox = QHBoxLayout(row_card)
            hbox.setContentsMargins(8, 6, 8, 6)
            hbox.setSpacing(8)
            info = QVBoxLayout()
            info.setSpacing(2)
            title_lbl = QLabel(str(item.get("title") or "Sem título"))
            title_lbl.setStyleSheet("color: #f4f4f5; font-size: 12px; font-weight: 600;")
            title_lbl.setWordWrap(True)
            artist_lbl = QLabel(str(item.get("channel") or "Canal desconhecido"))
            artist_lbl.setStyleSheet("color: #a1a1aa; font-size: 11px;")
            info.addWidget(title_lbl)
            info.addWidget(artist_lbl)
            remove_btn = QPushButton("✕")
            remove_btn.setFixedSize(26, 26)
            remove_btn.setStyleSheet(
                "QPushButton { background: #2c303a; color: #e4e4e7; border: none; border-radius: 6px; padding: 0; font-weight: bold; } "
                "QPushButton:hover { background: #dc2626; color: #ffffff; }"
            )
            remove_btn.clicked.connect(lambda _checked=False, vid=video_id: self.remove_from_queue(vid))
            hbox.addLayout(info, 1)
            hbox.addWidget(remove_btn)
            self.selected_cards_layout.addWidget(row_card)

    def update_selection_ui(self, *_: object) -> None:
        count = len(self.selected_queue)
        has_selection = count > 0
        self.selected_title_label.setText(f"Selecionadas ({count})")
        self.download_button.setText(f"Baixar selecionadas ({count})")
        self.download_button.setEnabled(has_selection)
        self.clear_queue_button.setEnabled(has_selection)

    @staticmethod
    def format_duration(seconds: Any) -> str:
        if not isinstance(seconds, (int, float)):
            return "duração desconhecida"
        return f"{int(seconds) // 60}:{int(seconds) % 60:02d}"

    def selected_items(self) -> list[dict[str, Any]]:
        return list(self.selected_queue.values())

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
        self.clear_queue_button.setEnabled(False)
        self.search_button.setEnabled(False)
        wants_mp3 = self.download_mp3_switch.isChecked()
        overlay = self.window().findChild(BatchProcessingOverlay)
        if overlay:
            overlay.start_batch(len(items), wants_mp3)
        self.status_label.setText(
            "Processando YouTube e consultando Chordify..."
            + (" O MP3 também será baixado." if wants_mp3 else " Sem baixar MP3.")
        )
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
        overlay = self.window().findChild(BatchProcessingOverlay)
        if overlay:
            overlay.update_status(status)
        self.status_label.setText(
            f"{status['status']} — {status.get('completed', 0)}/{status.get('total', 0)}"
        )

    def finish_download(self, *_: object) -> None:
        overlay = self.window().findChild(BatchProcessingOverlay)
        if overlay:
            overlay.hide()
        self.search_button.setEnabled(True)
        self.download_button.setEnabled(True)
        if self.download_thread:
            self.download_thread.quit()
            self.download_thread.wait()
            self.download_thread = None
            self.download_worker = None

    def download_failed(self, message: str) -> None:
        self.update_selection_ui()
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
        self.clear_selected_queue()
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


class ResponsiveTabWidget(QTabWidget):
    def minimumSizeHint(self) -> QSize:
        return QSize(0, 0)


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
        _check = ensure_check_icon()
        self.checkbox.setStyleSheet(
            "QCheckBox { spacing: 0; } QCheckBox::indicator { width: 20px; height: 20px; } "
            "QCheckBox::indicator:unchecked { background: #27272a; border: 2px solid #a1a1aa; border-radius: 4px; } "
            "QCheckBox::indicator:checked { background: #10b981; border: 2px solid #34d399; border-radius: 4px; "
            f"image: url({_check}); }}"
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

        menu_button = QPushButton()
        menu_button.setIcon(make_icon("dots", "#d4d4d8", 18))
        menu_button.setFixedSize(32, 26)
        menu_button.setToolTip("Ações")
        menu_button.setStyleSheet(
            "QPushButton { background: transparent; border: none; }"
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
        
        self.import_button = icon_button("upload", "Importar MP3", "Importar arquivos MP3")
        self.import_button.clicked.connect(self.import_mp3)
        self.redownload_button = icon_button("download", "Baixar novamente", "Baixar novamente")
        self.redownload_button.clicked.connect(self.redownload_selected)
        self.redownload_button.setEnabled(False)
        self.status_label = QLabel()
        self.status_label.setWordWrap(True)
        self.refresh_button = icon_button("refresh", "Atualizar", "Recarregar biblioteca")
        self.refresh_button.clicked.connect(self.reload)

        self.create_button = icon_button("plus", "Criar música", "Adicionar nova música")
        self.create_button.setStyleSheet(
            "background-color: #10b981; color: #09090b; font-weight: bold; padding: 6px 12px; border-radius: 6px;"
        )
        self.create_button.clicked.connect(self.create_song)
        self.select_all_button = icon_button("check", "Marcar todos", "Selecionar/desselecionar todos")
        self.select_all_button.clicked.connect(self.select_all_cards)
        self.remove_selected_button = icon_button("trash", "Remover selecionados", "Remover músicas marcadas")
        self.remove_selected_button.setStyleSheet(
            "background-color: #dc2626; color: white; font-weight: bold; padding: 6px 12px; border-radius: 6px;"
        )
        self.remove_selected_button.clicked.connect(self.remove_selected_songs)
        self.remove_selected_button.setEnabled(False)
        
        self._selected_card_ids = set()  # renomeado: não colide com o método selected_song_ids()

        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Buscar na biblioteca...")
        self.search_input.textChanged.connect(self.render_cards)
        set_search_icon(self.search_input)
        self.sync_button = icon_button("tablet", "Sincronizar tablet", "Sincronizar com o tablet")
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
        self._selected_card_ids.clear()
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
            self._selected_card_ids.add(song_id)
        else:
            self._selected_card_ids.discard(song_id)
        self.remove_selected_button.setEnabled(len(self._selected_card_ids) > 0)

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
        if not self._selected_card_ids:
            return
        count = len(self._selected_card_ids)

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

        ids_to_delete = list(self._selected_card_ids)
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
        self._selected_card_ids.clear()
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
        self.setStyleSheet(
            "QDialog { background: #141519; }"
            "QLabel { color: #f4f4f5; }"
            "QPushButton { background: #1b1e24; color: #f4f4f5; border: 1px solid #3c4049; border-radius: 7px; }"
            "QPushButton:hover { border-color: #00BFA5; color: #00BFA5; }"
        )
        self.qr_label = QLabel()
        self.qr_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.qr_label.setStyleSheet("QLabel { background: #f8fafc; border: 1px solid #2c2f37; border-radius: 10px; padding: 8px; }")
        self.url_input = QLineEdit(server.url)
        self.url_input.setReadOnly(True)
        self.token_input = QLineEdit(server.token)
        self.token_input.setReadOnly(True)
        self.info_label = QLabel()
        self.info_label.setWordWrap(True)
        self.info_label.setStyleSheet("QLabel { color: #94a3b8; font-size: 11px; }")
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
        instructions = QLabel(
            "No tablet, abra Sincronizar com desktop e escaneie o código.\n"
            "Mantenha o desktop e o tablet na mesma rede Wi-Fi."
        )
        instructions.setStyleSheet("QLabel { color: #94a3b8; font-size: 11px; }")
        layout.addWidget(instructions)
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

        self.play_button = icon_button("play", "Play", "Reproduzir")
        self.pause_button = icon_button("pause", "Pause", "Pausar")
        self.stop_button = icon_button("stop", "Stop", "Parar")
        self.back_button = icon_button("chevron-left", "-5s", "Voltar 5s")
        self.forward_button = icon_button("chevron-right", "+5s", "Avançar 5s")

        self.add_marker_button = icon_button("plus", "Adicionar seção no cursor", "Adicionar seção (M)")
        self.prompt_ai_button = icon_button("sparkles", "Prompt de Seções (IA)", "Gerar prompt para IA", "#ffffff", 16)
        self.prompt_ai_button.setStyleSheet(
            "background-color: #6366f1; color: #ffffff; font-weight: bold; padding: 8px 12px; border-radius: 6px;"
        )
        self.prompt_ai_button.clicked.connect(self.show_ai_prompt_modal)
        self.chordify_button = icon_button("music", "Buscar BPM, tom e cifras", "Consultar Chordify")
        self.chordify_login_button = icon_button("link", "Abrir login do Chordify", "Login Chordify")

        self.bpm_input = QLineEdit()
        self.bpm_input.setPlaceholderText("BPM")
        self.bpm_input.setMaximumWidth(120)
        self.key_input = QLineEdit()
        self.key_input.setPlaceholderText("Tom (ex.: G, Bb, F#m)")
        self.key_input.setMaximumWidth(180)
        self.original_key_input = QLineEdit()
        self.original_key_input.setPlaceholderText("Original")
        self.original_key_input.setMaximumWidth(150)

        self.save_metadata_button = icon_button("save", "Salvar BPM e tom", "Salvar metadados")
        self.export_markers_button = icon_button("upload", "Exportar marcadores", "Exportar JSON")
        self.import_markers_button = icon_button("download", "Importar marcadores (JSON)", "Importar JSON")
        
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
            sync_icon = QLabel()
            sync_icon.setPixmap(make_icon("tablet", "#00BFA5", 16).pixmap(16, 16))
            sync_icon.setToolTip("Sincronizada com o tablet")
            sync_icon.setStyleSheet("border: none; background: transparent;")
            layout.addWidget(sync_icon)

        # Botões compactos (sempre visíveis)
        btn_layout = QVBoxLayout()
        btn_layout.setSpacing(6)
        btn_layout.setContentsMargins(0, 0, 0, 0)

        rename_btn = QPushButton()
        rename_btn.setIcon(make_icon("pencil", "#f8fafc", 16))
        rename_btn.setFixedSize(30, 30)
        rename_btn.setToolTip("Renomear setlist")
        rename_btn.setStyleSheet(
            "QPushButton { background: #334155; border: none; border-radius: 6px; }"
            "QPushButton:hover { background: #00BFA5; }"
        )
        rename_btn.clicked.connect(lambda: self.rename_requested.emit(self.setlist_id))
        btn_layout.addWidget(rename_btn)

        delete_btn = QPushButton()
        delete_btn.setIcon(make_icon("trash", "#f8fafc", 16))
        delete_btn.setFixedSize(30, 30)
        delete_btn.setToolTip("Excluir setlist")
        delete_btn.setStyleSheet(
            "QPushButton { background: #334155; border: none; border-radius: 6px; }"
            "QPushButton:hover { background: #ef4444; }"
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

        drag_handle = QLabel()
        drag_handle.setPixmap(make_icon("grip", "#64748b", 14).pixmap(14, 14))
        drag_handle.setAlignment(Qt.AlignmentFlag.AlignCenter)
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

        for icon_name, signal, tooltip, color in [
            ("chevron-up", self.move_up, "Subir", "#94a3b8"),
            ("chevron-down", self.move_down, "Descer", "#94a3b8"),
            ("x", self.remove, "Remover", "#ef4444"),
        ]:
            btn = QPushButton()
            btn.setIcon(make_icon(icon_name, color, 14))
            btn.setFixedSize(28, 24)
            btn.setStyleSheet("QPushButton { background: transparent; border: none; }")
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
        self.new_setlist_btn = icon_button("plus", "Novo", "Criar nova setlist", "#0f172a", 16)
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
        set_search_icon(self.search_input)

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
        self.open_live_btn = icon_button("play", "Abrir no Ao Vivo", "Abrir na aba Ao Vivo", "#0f172a", 16)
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

        self.history_link = icon_button("clock", "Histórico de execuções", "Ver histórico", "#64748b", 14)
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
        self.sync = SyncPage(self.database, self.sync_server)
        self.live = LivePage(self.database)
        self.fullscreen_shortcut = QShortcut(QKeySequence(Qt.Key.Key_F11), self)
        self.fullscreen_shortcut.setContext(Qt.ShortcutContext.ApplicationShortcut)
        self.fullscreen_shortcut.activated.connect(self.toggle_fullscreen)
        self.fullscreen = False
        self.library.song_selected.connect(self.editor.load_song)
        self.library.navigate_to_editor.connect(self.go_to_editor_tab)  # <--- ADICIONADO
        self.library.sync_requested.connect(self.open_sync_dialog)
        self.sync.sync_requested.connect(self.open_sync_dialog)
        self.sync.status_message.connect(lambda text: self.statusBar().showMessage(text, 6000))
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
        self.sync_tab_badge = SyncTabBadge()
        self.sync.sync_activity.connect(self.sync_tab_badge.update_badge)
        if self.sync_server is not None:
            self.sync_tab_badge.update_badge(self.sync_server.snapshot())
        tabs.setCornerWidget(self.sync_tab_badge, Qt.Corner.TopRightCorner)
        self.setCentralWidget(tabs)
        self.centralWidget().setMinimumSize(1024, 600)
        self.live.countdown_overlay.setParent(self)
        self.live.countdown_overlay.setGeometry(self.rect())
        self.batch_overlay = BatchProcessingOverlay(self)
        self.batch_overlay.setGeometry(self.rect())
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
        self.live.shutdown()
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
        self.batch_overlay.setGeometry(self.rect())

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
        QTabBar::tab { background: #191b20; color: #a1a1aa; padding: 10px 16px; border: 1px solid #303238; border-bottom: 2px solid transparent; border-top-left-radius: 8px; border-top-right-radius: 8px; margin-right: 3px; }
        QTabBar::tab:selected { background: #292c33; color: #00BFA5; font-weight: 600; border-bottom: 2px solid #00BFA5; }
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
