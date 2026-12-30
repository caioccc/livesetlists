from __future__ import annotations

import datetime
import hashlib
import hmac
import json
import logging
import secrets
import socket
import sqlite3
import threading
import time
import uuid
from collections import defaultdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse
from urllib.request import urlopen

try:
    from . import loops
    from .common import metronome_click_path
    from .live_audio import PAD_CHANNELS, PAD_NAMES, pad_file
except ImportError:
    import loops
    from common import metronome_click_path
    from live_audio import PAD_CHANNELS, PAD_NAMES, pad_file

logger = logging.getLogger("live-setlists.sync")
# Nome de cada pad do tablet -> tom usado para localizar o arquivo.
PAD_KEYS = dict(zip(PAD_NAMES, ("C", "C#", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B")))

PROTOCOL_VERSION = 2
FORMAT = "live-setlists-sync"
SYNC_IDLE_TIMEOUT = 5.0
CONTENT_TYPES = {".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".wav": "audio/wav", ".ogg": "audio/ogg",
                 ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}


def _sync_id_for_file(file_path: str) -> str:
    name = Path(file_path).name.strip().casefold()
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"live-setlists:{name}"))


class SyncServer:
    def __init__(
        self,
        db_path: Path,
        app_dir: Path,
        host: str = "0.0.0.0",
        port: int = 8766,
        desktop_name: str | None = None,
        ip_address: str | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.app_dir = Path(app_dir)
        self.app_dir.mkdir(parents=True, exist_ok=True)
        self.host = host
        self.desktop_name = desktop_name or socket.gethostname()
        self.desktop_id = self._load_or_create("sync-desktop-id.txt", lambda: str(uuid.uuid4()))
        self.token_path = self.app_dir / "sync-token.txt"
        self.token = self._load_token()
        self.ip_address = ip_address or "127.0.0.1"
        self._fingerprints: dict[str, tuple[str, int, int, str | None]] = {}
        self._fingerprint_lock = threading.Lock()
        self._activity_lock = threading.Lock()
        self._last_seen_at: float | None = None
        self._last_client_ip: str | None = None
        self._active_sync: dict[str, Any] | None = None
        self._last_sync: dict[str, Any] | None = None
        self.server: ThreadingHTTPServer | None = None
        self.thread: threading.Thread | None = None
        self.port = port
        self._start(port)

    def _load_or_create(self, name: str, factory) -> str:
        path = self.app_dir / name
        if path.is_file():
            value = path.read_text(encoding="utf-8").strip()
            if value:
                return value
        value = factory()
        path.write_text(value, encoding="utf-8")
        return value

    def _load_token(self) -> str:
        if self.token_path.is_file():
            token = self.token_path.read_text(encoding="utf-8").strip()
            if token:
                return token
        token = secrets.token_urlsafe(24)
        self.token_path.write_text(token, encoding="utf-8")
        return token

    def regenerate_token(self) -> str:
        self.token = secrets.token_urlsafe(24)
        self.token_path.write_text(self.token, encoding="utf-8")
        return self.token

    @property
    def url(self) -> str:
        return f"http://{self.ip_address}:{self.port}"

    def pairing_payload(self) -> str:
        return json.dumps(
            {
                "v": 1,
                "url": self.url,
                "token": self.token,
                "desktop": self.desktop_name,
                "id": self.desktop_id,
            },
            ensure_ascii=False,
        )

    def _start(self, port: int) -> None:
        last_error: OSError | None = None
        for candidate in range(port, port + 10):
            try:
                self.server = ThreadingHTTPServer((self.host, candidate), self._handler_type())
                self.port = candidate
                break
            except OSError as error:
                last_error = error
        if self.server is None:
            raise last_error or OSError("Não foi possível abrir a porta de sincronização.")
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self) -> None:
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
            self.server = None
        if self.thread is not None:
            self.thread.join(timeout=2)
            self.thread = None

    @staticmethod
    def _stage_for_path(path: str) -> str:
        if path == "/api/sync/library":
            return "setlists"
        if path.startswith("/api/sync/audio/"):
            return "mp3"
        if path.startswith("/api/sync/thumbnail/"):
            return "metadata"
        if path.startswith(("/api/sync/loop/", "/api/sync/pad/", "/api/sync/click")):
            return "loops"
        return "setlists"

    def _finish_sync_locked(self, now: float, mark_completed: bool = True) -> None:
        sync = self._active_sync
        if sync is None:
            return
        summary = {
            key: sync[key]
            for key in (
                "setlists",
                "songs",
                "chords",
                "markers",
                "audio_downloads",
                "total_bytes",
                "transferred_bytes",
            )
        }
        summary.update(
            {
                "started_at": sync["started_at"],
                "finished_at": now,
                "status": "completed" if mark_completed else "interrupted",
                "progress": 100 if mark_completed else sync["progress"],
            }
        )
        if mark_completed:
            self._last_sync = summary
        self._active_sync = None

    def _refresh_progress_locked(self, sync: dict[str, Any]) -> None:
        total = int(sync["total_bytes"] or 0)
        if total > 0:
            ratio = min(1.0, sync["transferred_bytes"] / total)
            progress = 15 + int(ratio * 75)
        else:
            progress = 22 if sync["stage"] == "setlists" else 85
        if sync["stage"] == "loops":
            progress = max(progress, 92)
        elif sync["stage"] == "metadata":
            progress = max(progress, 96)
        sync["progress"] = min(99, max(8, progress))

    def _record_request(self, client_ip: str, path: str) -> None:
        now = time.time()
        with self._activity_lock:
            self._last_seen_at = now
            self._last_client_ip = client_ip
            sync = self._active_sync
            if sync is None or now - sync["last_activity_at"] > SYNC_IDLE_TIMEOUT:
                self._finish_sync_locked(now, mark_completed=False)
                return
            sync["last_activity_at"] = now
            sync["stage"] = self._stage_for_path(path)
            sync["requests"] += 1
            if path.startswith("/api/sync/audio/"):
                name = sync["song_names"].get(path.rsplit("/", 1)[-1], "")
                sync["audio_downloads"] += 1
                sync["detail"] = f"Áudio MP3 • {name}" if name else "Transferindo áudio MP3"
            elif path == "/api/sync/library":
                sync["detail"] = "Biblioteca recebida pelo tablet"
            elif sync["stage"] == "loops":
                sync["detail"] = "Loops e pads de FX"
            elif sync["stage"] == "metadata":
                sync["detail"] = "Metadados e thumbnails"
            self._refresh_progress_locked(sync)

    def _record_bytes(self, sent_bytes: int) -> None:
        if sent_bytes <= 0:
            return
        with self._activity_lock:
            sync = self._active_sync
            if sync is None:
                return
            sync["transferred_bytes"] += sent_bytes
            total = int(sync["total_bytes"] or 0)
            if total > 0:
                sync["transferred_bytes"] = min(total, sync["transferred_bytes"])
            self._refresh_progress_locked(sync)

    def _begin_sync(self, payload: dict[str, Any], client_ip: str) -> None:
        now = time.time()
        songs = payload.get("songs") or []
        with self._activity_lock:
            self._last_seen_at = now
            self._last_client_ip = client_ip
            self._finish_sync_locked(now, mark_completed=False)
            self._active_sync = {
                "started_at": now,
                "last_activity_at": now,
                "stage": "setlists",
                "progress": 10,
                "detail": "Biblioteca enviada • aguardando transferência do tablet",
                "total_bytes": sum(int(song.get("size") or 0) for song in songs if song.get("audio_available")),
                "transferred_bytes": 0,
                "setlists": len(payload.get("setlists") or []),
                "songs": len(songs),
                "chords": sum(len(song.get("chords") or []) for song in songs),
                "markers": sum(len(song.get("sections") or []) for song in songs),
                "audio_downloads": 0,
                "requests": 0,
                "song_names": {
                    str(song.get("sync_id") or ""): str(song.get("file_name") or "")
                    for song in songs
                },
            }

    def snapshot(self) -> dict[str, Any]:
        now = time.time()
        with self._activity_lock:
            if self._active_sync is not None and now - self._active_sync["last_activity_at"] >= SYNC_IDLE_TIMEOUT:
                self._finish_sync_locked(now)
            active = dict(self._active_sync) if self._active_sync is not None else None
            if active is not None:
                active.pop("song_names", None)
            last_sync = dict(self._last_sync) if self._last_sync is not None else None
        return {
            "server_ok": self.server is not None,
            "port": self.port,
            "ip": self.ip_address,
            "url": self.url,
            "desktop_name": self.desktop_name,
            "token": self.token,
            "last_seen_at": self._last_seen_at,
            "last_client_ip": self._last_client_ip,
            "status": "syncing" if active is not None else "ready",
            "active": active,
            "last_sync": last_sync,
        }

    def check_connection(self, timeout: float = 2.0) -> dict[str, Any]:
        started = time.monotonic()
        try:
            with urlopen(f"http://127.0.0.1:{self.port}/api/sync/health", timeout=timeout) as response:
                health = json.loads(response.read().decode("utf-8"))
            connection = self._connect()
            try:
                songs = connection.execute("SELECT COUNT(*) FROM songs").fetchone()[0]
                setlists = connection.execute("SELECT COUNT(*) FROM setlists").fetchone()[0]
            finally:
                connection.close()
            return {
                "ok": True,
                "latency_ms": int((time.monotonic() - started) * 1000),
                "health": health,
                "info": {"songs": songs, "setlists": setlists},
            }
        except (OSError, ValueError, json.JSONDecodeError, sqlite3.Error) as error:
            return {
                "ok": False,
                "latency_ms": int((time.monotonic() - started) * 1000),
                "error": str(error),
            }

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.db_path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def _ensure_sync_ids(self, connection: sqlite3.Connection) -> None:
        song_columns = {
            row["name"] for row in connection.execute("PRAGMA table_info(songs)").fetchall()
        }
        if "sync_id" not in song_columns:
            connection.execute("ALTER TABLE songs ADD COLUMN sync_id TEXT")
        for row in connection.execute(
            "SELECT id, file_path FROM songs WHERE sync_id IS NULL OR sync_id = ''"
        ).fetchall():
            connection.execute(
                "UPDATE songs SET sync_id = ? WHERE id = ?",
                (_sync_id_for_file(row["file_path"]), row["id"]),
            )
        setlist_columns = {
            row["name"] for row in connection.execute("PRAGMA table_info(setlists)").fetchall()
        }
        if "sync_id" not in setlist_columns:
            connection.execute("ALTER TABLE setlists ADD COLUMN sync_id TEXT")
        for row in connection.execute(
            "SELECT id FROM setlists WHERE sync_id IS NULL OR sync_id = ''"
        ).fetchall():
            connection.execute(
                "UPDATE setlists SET sync_id = ? WHERE id = ?",
                (str(uuid.uuid4()), row["id"]),
            )
        connection.commit()

    def _fingerprint(self, sync_id: str, file_path: str) -> tuple[int, str | None, bool]:
        path = Path(file_path)
        try:
            stat = path.stat()
            if not path.is_file():
                raise OSError
        except OSError:
            return 0, None, False
        key = (str(path), stat.st_mtime_ns, stat.st_size)
        with self._fingerprint_lock:
            cached = self._fingerprints.get(sync_id)
            if cached is not None and (cached[0], cached[1], cached[2]) == key:
                return cached[2], cached[3], True
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        value = digest.hexdigest()
        with self._fingerprint_lock:
            self._fingerprints[sync_id] = (str(path), stat.st_mtime_ns, stat.st_size, value)
        return stat.st_size, value, True

    def _file_info(self, path: Path | None) -> dict[str, Any] | None:
        """Tamanho, hash e extensão para o tablet saber se precisa baixar de novo."""
        if path is None:
            return None
        size, sha256, available = self._fingerprint(f"file:{path}", str(path))
        return {"size": size, "sha256": sha256, "ext": path.suffix.lower()} if available else None

    def _song_file(self, kind: str, sync_id: str) -> Path | None:
        column = {"thumbnail": "thumbnail", "loop": "loop_path"}[kind]
        connection = self._connect()
        try:
            row = connection.execute(f"SELECT {column} FROM songs WHERE sync_id = ?", (sync_id,)).fetchone()
        finally:
            connection.close()
        value = str(row[0] or "") if row else ""
        if not value or value.startswith("http"):
            return None
        if kind == "loop":
            return loops.loop_file(value)
        path = Path(value)
        return path if path.is_file() and path.suffix.lower() in CONTENT_TYPES else None

    def _stage_file(self, parts: list[str]) -> Path | None:
        """Resolve /pad/<camada>/<nome> e /click sem aceitar caminhos do cliente."""
        if parts == ["click"]:
            path = metronome_click_path()
            return path if path.is_file() else None
        if len(parts) == 3 and parts[0] == "pad" and parts[1] in PAD_CHANNELS and parts[2] in PAD_KEYS:
            return pad_file(parts[1], PAD_KEYS[parts[2]])
        return None

    def _stage_assets(self) -> dict[str, Any]:
        pads = []
        for layer in PAD_CHANNELS:
            for name, key in PAD_KEYS.items():
                info = self._file_info(pad_file(layer, key))
                if info:
                    pads.append({"layer": layer, "name": name, **info})
        return {"click": self._file_info(self._stage_file(["click"])), "pads": pads}

    def library_payload(self) -> dict[str, Any]:
        connection = self._connect()
        try:
            self._ensure_sync_ids(connection)
            selected_setlists = connection.execute(
                """
                SELECT sl.id, sl.sync_id, sl.name, sl.notes
                FROM sync_setlists ss
                JOIN setlists sl ON sl.id = ss.setlist_id
                ORDER BY sl.name COLLATE NOCASE
                """
            ).fetchall()
            songs = connection.execute(
                """
                SELECT DISTINCT s.*
                FROM songs s
                JOIN setlist_songs members ON members.song_id = s.id
                JOIN sync_setlists selected ON selected.setlist_id = members.setlist_id
                ORDER BY s.title COLLATE NOCASE
                """
            ).fetchall()
            sections: dict[int, list[dict[str, Any]]] = defaultdict(list)
            for row in connection.execute(
                "SELECT song_id, name, start_ms, end_ms FROM sections ORDER BY song_id, start_ms, id"
            ).fetchall():
                sections[row["song_id"]].append(
                    {
                        "name": row["name"],
                        "start_ms": int(row["start_ms"] or 0),
                        **({"end_ms": int(row["end_ms"])} if row["end_ms"] is not None else {}),
                    }
                )
            chords: dict[int, list[dict[str, Any]]] = defaultdict(list)
            for row in connection.execute(
                """
                SELECT song_id, note, note_fmt, start_seconds, end_seconds, tempo
                FROM song_chords ORDER BY song_id, start_seconds
                """
            ).fetchall():
                chords[row["song_id"]].append(
                    {
                        "note": row["note"],
                        "note_fmt": row["note_fmt"] or row["note"],
                        "start": float(row["start_seconds"]),
                        "end": float(row["end_seconds"]),
                        "tempo": row["tempo"],
                    }
                )

            payload_songs = []
            unavailable_songs = []
            for song in songs:
                sync_id = song["sync_id"]
                size, sha256, available = self._fingerprint(sync_id, song["file_path"])
                if not available:
                    unavailable_songs.append(song["title"])
                payload_songs.append(
                    {
                        "sync_id": sync_id,
                        "file_name": Path(song["file_path"]).name,
                        "audio_available": available,
                        "size": size,
                        "sha256": sha256,
                        "title": song["title"],
                        "artist": song["artist"] or "",
                        "duration_ms": int(song["duration_ms"] or 0),
                        "bpm": song["bpm"],
                        "original_key": song["original_key"] or "",
                        "musical_key": song["musical_key"] or "",
                        "stage_notes": song["stage_notes"] or "",
                        "youtube_id": song["youtube_id"] or "",
                        "youtube_url": song["youtube_url"] or "",
                        # Caminho local não serve para o tablet: ele baixa o arquivo pelo endpoint.
                        "thumbnail": (
                            song["thumbnail"] if str(song["thumbnail"] or "").startswith("http")
                            else f"https://i.ytimg.com/vi/{song['youtube_id']}/hqdefault.jpg" if song["youtube_id"]
                            else ""
                        ),
                        "thumbnail_file": self._file_info(self._song_file("thumbnail", sync_id)),
                        "loop": {
                            "path": song["loop_path"],
                            "volume": 80 if song["loop_volume"] is None else int(song["loop_volume"]),
                            "file": self._file_info(self._song_file("loop", sync_id)),
                        } if "loop_path" in song.keys() and song["loop_path"] else None,
                        "sections": sections[song["id"]],
                        "chords": chords[song["id"]],
                    }
                )

            members: dict[int, list[dict[str, Any]]] = defaultdict(list)
            for row in connection.execute(
                """
                SELECT ss.setlist_id, ss.position, s.sync_id
                FROM setlist_songs ss JOIN songs s ON s.id = ss.song_id
                ORDER BY ss.setlist_id, ss.position
                """
            ).fetchall():
                if not row["sync_id"]:
                    continue
                members[row["setlist_id"]].append(
                    {"song_sync_id": row["sync_id"], "position": int(row["position"])}
                )
            payload_setlists = [
                {
                    "sync_id": row["sync_id"],
                    "name": row["name"],
                    "notes": row["notes"] or "",
                    "items": members[row["id"]],
                }
                for row in selected_setlists
            ]
            return {
                "format": FORMAT,
                "version": PROTOCOL_VERSION,
                "desktop_id": self.desktop_id,
                "desktop": self.desktop_name,
                "generated_at": datetime.datetime.now().astimezone().isoformat(),
                "songs": payload_songs,
                "setlists": payload_setlists,
                "assets": self._stage_assets(),
                "unavailable_songs": unavailable_songs,
            }
        finally:
            connection.close()

    def _audio_file(self, sync_id: str) -> Path | None:
        connection = self._connect()
        try:
            row = connection.execute(
                "SELECT file_path FROM songs WHERE sync_id = ?", (sync_id,)
            ).fetchone()
        finally:
            connection.close()
        if not row:
            return None
        path = Path(row["file_path"])
        return path if path.is_file() else None

    def _handler_type(self):
        sync_server = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def _token(self) -> str:
                header = self.headers.get("X-Sync-Token", "")
                if header:
                    return header
                query = parse_qs(urlparse(self.path).query)
                return (query.get("token") or [""])[0]

            def _authorized(self) -> bool:
                authorized = hmac.compare_digest(self._token(), sync_server.token)
                if authorized:
                    sync_server._record_request(
                        self.client_address[0], unquote(urlparse(self.path).path)
                    )
                return authorized

            def _send_json(self, payload: dict[str, Any], status: int = 200) -> None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def _send_error(self, status: int, message: str) -> None:
                self._send_json({"error": message}, status)

            def do_GET(self) -> None:
                self._handle(head=False)

            def do_HEAD(self) -> None:
                self._handle(head=True)

            def _handle(self, head: bool) -> None:
                parsed = urlparse(self.path)
                path = unquote(parsed.path)
                if path == "/api/sync/health":
                    self._send_json({"status": "ok", "version": PROTOCOL_VERSION})
                    return
                if not self._authorized():
                    self._send_error(401, "Token de sincronização inválido.")
                    return
                if path == "/api/sync/info":
                    try:
                        connection = sync_server._connect()
                        try:
                            songs = connection.execute("SELECT COUNT(*) FROM songs").fetchone()[0]
                            setlists = connection.execute("SELECT COUNT(*) FROM setlists").fetchone()[0]
                        finally:
                            connection.close()
                        self._send_json(
                            {
                                "status": "ok",
                                "protocol": PROTOCOL_VERSION,
                                "desktop_id": sync_server.desktop_id,
                                "desktop": sync_server.desktop_name,
                                "songs": songs,
                                "setlists": setlists,
                            }
                        )
                    except sqlite3.Error as error:
                        self._send_error(500, f"Banco indisponível: {error}")
                    return
                if path == "/api/sync/library":
                    try:
                        payload = sync_server.library_payload()
                        sync_server._begin_sync(payload, self.client_address[0])
                        self._send_json(payload)
                    except (OSError, sqlite3.Error) as error:
                        logger.exception("Falha ao montar biblioteca de sincronização")
                        self._send_error(500, f"Falha ao ler biblioteca: {error}")
                    return
                if path.startswith("/api/sync/audio/"):
                    sync_id = path.rsplit("/", 1)[-1]
                    self._send_audio(sync_id, head)
                    return
                parts = path.removeprefix("/api/sync/").split("/")
                if len(parts) == 2 and parts[0] in ("thumbnail", "loop"):
                    self._send_file(sync_server._song_file(parts[0], parts[1]), head)
                    return
                if parts[0] in ("pad", "click"):
                    self._send_file(sync_server._stage_file(parts), head)
                    return
                self._send_error(404, "Rota não encontrada.")

            def _send_audio(self, sync_id: str, head: bool) -> None:
                self._send_file(sync_server._audio_file(sync_id), head, sync_id)

            def _send_file(self, path: Path | None, head: bool, etag: str = "") -> None:
                if path is None:
                    self._send_error(404, "Arquivo não encontrado no desktop.")
                    return
                try:
                    size = path.stat().st_size
                    start = 0
                    end = size - 1
                    status = 200
                    range_header = self.headers.get("Range", "")
                    if range_header.startswith("bytes="):
                        spec = range_header[6:].split(",", 1)[0].strip()
                        try:
                            if spec.startswith("-"):
                                suffix = int(spec[1:])
                                start = max(0, size - suffix)
                            else:
                                left, _, right = spec.partition("-")
                                start = int(left)
                                if right:
                                    end = min(int(right), size - 1)
                        except ValueError:
                            self._send_error(416, "Intervalo inválido.")
                            return
                        if start < 0 or start >= size or end < start:
                            self.send_response(416)
                            self.send_header("Content-Range", f"bytes */{size}")
                            self.send_header("Content-Length", "0")
                            self.end_headers()
                            return
                        status = 206
                    length = max(0, end - start + 1)
                    self.send_response(status)
                    self.send_header("Content-Type", CONTENT_TYPES.get(path.suffix.lower(), "application/octet-stream"))
                    self.send_header("Content-Length", str(length))
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("ETag", f'"{etag or path.name}-{size}"')
                    if status == 206:
                        self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                    self.end_headers()
                    if head:
                        return
                    with path.open("rb") as handle:
                        handle.seek(start)
                        remaining = length
                        while remaining > 0:
                            chunk = handle.read(min(1024 * 1024, remaining))
                            if not chunk:
                                break
                            self.wfile.write(chunk)
                            remaining -= len(chunk)
                    if not head:
                        sync_server._record_bytes(length)
                except (BrokenPipeError, ConnectionResetError):
                    return
                except OSError as error:
                    logger.exception("Falha ao enviar arquivo")
                    try:
                        self._send_error(500, f"Falha ao enviar áudio: {error}")
                    except OSError:
                        pass

            def log_message(self, *_: object) -> None:
                return

        return Handler
