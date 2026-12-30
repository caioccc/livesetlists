"""Tela Ao vivo (player de palco) e controle remoto."""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QTimer, QUrl, QVariantAnimation, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtMultimedia import QMediaPlayer, QSoundEffect
from PySide6.QtWidgets import QComboBox, QFrame, QHBoxLayout, QScrollArea, QVBoxLayout, QWidget

try:
    from . import loops
    from .common import (
        format_time, local_ip_address, metronome_click_path, section_color,
        song_thumbnail_pixmap, transpose_chord,
    )
    from .live_audio import (
        CHANNELS, PAD_CHANNELS, PAD_FADE_MS, RAMP_CHANNELS, RAMP_MS, LoopingPlayer, MixerState, Transport, pad_file,
    )
    from .live_widgets import (
        LIVE_STYLE, ChannelStrip, CountdownOverlay, SongTile, Timeline, ToggleSwitch, button, label,
    )
except ImportError:
    import loops
    from common import (
        format_time, local_ip_address, metronome_click_path, section_color,
        song_thumbnail_pixmap, transpose_chord,
    )
    from live_audio import (
        CHANNELS, PAD_CHANNELS, PAD_FADE_MS, RAMP_CHANNELS, RAMP_MS, LoopingPlayer, MixerState, Transport, pad_file,
    )
    from live_widgets import (
        LIVE_STYLE, ChannelStrip, CountdownOverlay, SongTile, Timeline, ToggleSwitch, button, label,
    )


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
'<\\/b><br>Secao: '+s.section+'<br>Tom: '+(s.key||'—')+' | BPM: '+(s.bpm||'—')+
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

    def __init__(self, database: Any) -> None:
        super().__init__()
        self.database = database
        self.current_songs: list[Any] = []
        self.current_index = -1
        self.song: Any = None
        self.current_sections: list[Any] = []
        self.signature: tuple = ()
        self.active_section_index = 0
        self.transpose_steps = 0
        self.custom_key = ""
        self.live_bpm: float | None = None
        self.loop_section = False
        self.countdown_active = False
        self.last_horizontal_key = 0.0
        self.current_position_ms = 0
        self.current_section_title = "Nenhuma seção"
        self.remote_song_title: str | None = None
        self.remote_bpm: float | None = None
        self.remote_playing = False
        self.performance_run_id: int | None = None
        self.performance_event_id: int | None = None
        self.performance_started_ms = 0
        self.performance_event_started_ms = 0

        self.mixer = MixerState()
        self.transport = Transport(self)
        self.pads = {layer: LoopingPlayer(self) for layer in PAD_CHANNELS}
        self.releasing: list[tuple[str, LoopingPlayer]] = []  # pads em fade-out
        self.pads_on = False
        self.ramp_animation = QVariantAnimation(self)
        self.ramp_animation.valueChanged.connect(self.set_ramp_level)
        self.loop_player = LoopingPlayer(self)
        self.click_sounds = []
        for _ in range(4):
            sound = QSoundEffect(self)
            sound.setSource(QUrl.fromLocalFile(str(metronome_click_path())))
            self.click_sounds.append(sound)
        self.click_index = 0
        self.metronome_timer = QTimer(self)
        self.metronome_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.metronome_timer.timeout.connect(self.metronome_tick)

        self._build_ui()
        for channel, strip in self.strips.items():
            strip.fader.setValue(self.mixer.volume[channel])
            strip.mute.setChecked(channel in self.mixer.muted)
            strip.volume_changed.connect(self.set_channel_volume)
            strip.mute_changed.connect(self.set_channel_mute)
            strip.solo_changed.connect(self.set_channel_solo)

        self.transport.position_changed.connect(self.on_position_changed)
        self.transport.playing_changed.connect(self.on_playing_changed)
        self.transport.duration_found.connect(self.on_duration_found)
        self.timeline.seek_requested.connect(self.seek)
        self.remote_action.connect(self.handle_remote_action)
        self.countdown_overlay = CountdownOverlay(self.window())
        self.countdown_overlay.finished.connect(self.finish_countdown)
        self._create_shortcuts()
        self.reset()
        self.refresh_setlists()

        self.remote_server: RemoteControlServer | None = None
        try:
            self.remote_server = RemoteControlServer(self)
        except OSError:
            self.remote_label.setText("Controle remoto indisponível (porta 8765 ocupada)")

    # ---------- montagem da tela ----------
    def _panel(self) -> tuple[QFrame, QVBoxLayout]:
        frame = QFrame()
        frame.setObjectName("panel")
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(12, 8, 12, 8)
        return frame, layout

    def _scroll(self, name: str, box: type) -> tuple[QScrollArea, Any]:
        content = QWidget()
        content.setObjectName(name)
        layout = box(content)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setWidget(content)
        area.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        area.viewport().setAutoFillBackground(False)
        content.setAutoFillBackground(False)
        return area, layout

    def _build_ui(self) -> None:
        self.setObjectName("livePage")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(LIVE_STYLE)

        self.setlist_combo = QComboBox()
        self.setlist_combo.setPlaceholderText("Selecione uma setlist")
        self.setlist_combo.setMinimumWidth(280)
        self.setlist_combo.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.setlist_combo.currentIndexChanged.connect(self.load_setlist)
        self.remote_label = label(f"Controle remoto: http://{local_ip_address()}:8765", "muted")
        header = QHBoxLayout()
        header.addWidget(label("LIVE SETLISTS  •  PLAYER DE PALCO", "heading"))
        header.addStretch()
        header.addWidget(self.setlist_combo)
        header.addStretch()
        header.addWidget(self.remote_label)

        songs_panel, songs_layout = self._panel()
        songs_header = QHBoxLayout()
        songs_header.addWidget(label("MÚSICAS DA SETLIST", "heading"))
        songs_header.addStretch()
        self.song_counter = label("", "muted")
        songs_header.addWidget(self.song_counter)
        self.song_area, self.song_row = self._scroll("songRow", QHBoxLayout)
        self.song_row.setAlignment(Qt.AlignmentFlag.AlignLeft)
        self.song_area.setFixedHeight(144)
        songs_layout.addLayout(songs_header)
        songs_layout.addWidget(self.song_area)
        self.tiles: list[SongTile] = []

        sections_panel, sections_layout = self._panel()
        sections_layout.addWidget(label("SEÇÕES  •  Toque para selecionar", "heading"))
        self.stage_notes = label()
        self.stage_notes.setWordWrap(True)
        self.stage_notes.setStyleSheet("color: #fbbf24; font-weight: 600;")
        sections_layout.addWidget(self.stage_notes)
        self.section_area, self.section_column = self._scroll("sectionList", QVBoxLayout)
        self.section_column.setAlignment(Qt.AlignmentFlag.AlignTop)
        sections_layout.addWidget(self.section_area, 1)
        self.section_buttons: list[Any] = []

        mixer_panel, mixer_layout = self._panel()
        mixer_layout.addWidget(label("MIXER DE PALCO", "heading"))
        channels = QHBoxLayout()
        self.strips = {}
        for channel, title in CHANNELS:
            self.strips[channel] = ChannelStrip(channel, title)
            channels.addWidget(self.strips[channel], 1)
        mixer_layout.addLayout(channels, 1)

        middle = QHBoxLayout()
        middle.addWidget(sections_panel, 2)
        middle.addWidget(mixer_panel, 5)

        timeline_panel, timeline_layout = self._panel()
        timeline_layout.addWidget(label("LINHA DO TEMPO", "heading"))
        self.timeline = Timeline()
        timeline_layout.addWidget(self.timeline)

        controls = QHBoxLayout()
        self.key_label = label()
        self.bpm_label = label()
        self.beat_indicator = label("●")
        self.beat_indicator.setStyleSheet("color: #475569; font-size: 18px;")
        for text, tooltip, slot in (
            ("Tom −", "Baixar meio tom", lambda: self.change_transposition(-1)),
            (None, "", self.key_label),
            ("Tom +", "Subir meio tom", lambda: self.change_transposition(1)),
            ("BPM −", "Diminuir 1 BPM", lambda: self.change_live_bpm(-1)),
            (None, "", self.bpm_label),
            ("BPM +", "Aumentar 1 BPM", lambda: self.change_live_bpm(1)),
        ):
            if text is None:
                controls.addWidget(slot)
                continue
            control = button(text, tooltip=tooltip)
            control.clicked.connect(slot)
            controls.addWidget(control)
        controls.addWidget(self.beat_indicator)
        controls.addStretch()
        self.play_button = None
        for text, tooltip, slot in (
            ("⏮", "Música anterior", lambda: self.step_song(-1)),
            ("▶", "Play (Espaço)", self.start_playback),
            ("⏸", "Pause", self.pause),
            ("■", "Stop", self.stop),
            ("⏭", "Próxima música", lambda: self.step_song(1)),
        ):
            control = button(text, "transport", tooltip)
            control.clicked.connect(slot)
            controls.addWidget(control)
            if text == "▶":
                control.setCheckable(True)
                self.play_button = control
        controls.addStretch()
        self.ramp_button = button(
            "Rampa", tooltip="Baixar instrumentos até zero (R). Clique de novo para voltar.", checkable=True
        )
        self.ramp_button.toggled.connect(self.set_ramp)
        controls.addWidget(self.ramp_button)
        self.countin_switch = ToggleSwitch("Contagem")
        self.countin_switch.setToolTip("Contar 1-2-3-4 depois do Play")
        self.countin_switch.setChecked(bool(loops.load_setting("live_count_in", False)))
        self.countin_switch.toggled.connect(lambda on: loops.save_setting("live_count_in", on))
        controls.addWidget(self.countin_switch)
        loop_button = button("Loop seção", tooltip="Repetir a seção atual", checkable=True)
        loop_button.toggled.connect(self.set_loop_section)
        controls.addWidget(loop_button)
        timeline_layout.addLayout(controls)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(8)
        layout.addLayout(header)
        layout.addWidget(songs_panel)
        layout.addLayout(middle, 1)
        layout.addWidget(timeline_panel)

    def _create_shortcuts(self) -> None:
        for key, slot in (
            (Qt.Key.Key_Space, self.toggle_play_pause),
            (Qt.Key.Key_Up, lambda: self.navigate_section(-1)),
            (Qt.Key.Key_Down, lambda: self.navigate_section(1)),
            (Qt.Key.Key_Left, lambda: self.navigate_song_on_double_press(-1)),
            (Qt.Key.Key_Right, lambda: self.navigate_song_on_double_press(1)),
            (Qt.Key.Key_C, lambda: self.strips["click"].mute.toggle()),
            (Qt.Key.Key_P, self.toggle_pads_mute),
            (Qt.Key.Key_R, lambda: self.ramp_button.toggle()),
        ):
            QShortcut(QKeySequence(key), self).activated.connect(slot)

    # ---------- mixer ----------
    def set_channel_volume(self, channel: str, value: int) -> None:
        self.mixer.volume[channel] = value
        self.apply_mix()

    def set_channel_mute(self, channel: str, muted: bool) -> None:
        (self.mixer.muted.add if muted else self.mixer.muted.discard)(channel)
        self.apply_mix()

    def set_channel_solo(self, channel: str, solo: bool) -> None:
        (self.mixer.solo.add if solo else self.mixer.solo.discard)(channel)
        self.apply_mix()

    def toggle_pads_mute(self) -> None:
        mute = any(channel not in self.mixer.muted for channel in PAD_CHANNELS)
        for channel in PAD_CHANNELS:
            self.strips[channel].mute.setChecked(mute)

    def apply_mix(self) -> None:
        for sound in self.click_sounds:
            sound.setVolume(self.mixer.gain("click"))
        for channel, pad in self.pads.items():
            pad.set_level(self.mixer.gain(channel))
        for channel, pad in self.releasing:
            pad.set_level(self.mixer.gain(channel))
        self.loop_player.set_level(self.mixer.gain("loop"))
        self.transport.output.setVolume(self.mixer.gain("fx"))

    # ---------- pads e rampa ----------
    def play_pads(self) -> None:
        self.pads_on = True
        for pad in self.pads.values():
            pad.play()

    def release_pads(self) -> None:
        """Fade-out dos pads em execução; players novos ficam prontos, em silêncio."""
        self.pads_on = False
        for layer, pad in list(self.pads.items()):
            if pad.player.playbackState() != QMediaPlayer.PlaybackState.PlayingState:
                continue
            fresh = LoopingPlayer(self)
            fresh.load(pad.path)
            fresh.set_level(self.mixer.gain(layer))
            self.pads[layer] = fresh
            entry = (layer, pad)
            self.releasing.append(entry)
            pad.fade_out(PAD_FADE_MS, lambda item=entry: self.discard_pad(item))

    def discard_pad(self, entry: tuple[str, LoopingPlayer]) -> None:
        if entry in self.releasing:
            self.releasing.remove(entry)
            entry[1].player.stop()
            entry[1].deleteLater()

    def set_ramp(self, down: bool) -> None:
        self.ramp_animation.stop()
        start, end = self.mixer.ramp, 0.0 if down else 1.0
        self.ramp_button.setText("Voltar rampa" if down else "Rampa")
        if start == end:
            return
        self.ramp_animation.setStartValue(float(start))
        self.ramp_animation.setEndValue(end)
        self.ramp_animation.setDuration(max(1, int(RAMP_MS * abs(end - start))))
        self.ramp_animation.start()

    def set_ramp_level(self, value: float) -> None:
        self.mixer.ramp = value
        for channel in RAMP_CHANNELS:
            self.strips[channel].show_level(value)
        self.apply_mix()

    def clear_ramp(self) -> None:
        """Volta ao volume normal na hora (stop e troca de música)."""
        self.ramp_animation.stop()
        self.ramp_button.blockSignals(True)
        self.ramp_button.setChecked(False)
        self.ramp_button.blockSignals(False)
        self.ramp_button.setText("Rampa")
        self.set_ramp_level(1.0)

    def set_channel_visible(self, channel: str, visible: bool) -> None:
        self.mixer.set_visible(channel, visible)
        self.strips[channel].setVisible(visible)

    # ---------- setlist e música ----------
    def refresh_setlists(self) -> None:
        current = self.setlist_combo.currentData()
        self.setlist_combo.blockSignals(True)
        self.setlist_combo.clear()
        for row in self.database.setlists():
            count = len(self.database.setlist_songs(row["id"]))
            total = format_time(self.database.setlist_duration_ms(row["id"]))
            self.setlist_combo.addItem(f"{row['name']}  ({count} músicas • {total})", row["id"])
        index = self.setlist_combo.findData(current) if current is not None else -1
        self.setlist_combo.setCurrentIndex(index)
        self.setlist_combo.blockSignals(False)
        if index >= 0:
            self.load_setlist()
        elif current is not None:
            self.reset()

    def load_setlist(self) -> None:
        setlist_id = self.setlist_combo.currentData()
        if setlist_id is None:
            return
        if self.performance_run_id is None:
            self.performance_run_id = self.database.start_performance(int(setlist_id))
            self.performance_started_ms = int(time.monotonic() * 1000)
        selected = self.song["id"] if self.song else None
        self.current_songs = self.database.setlist_songs(setlist_id)
        if not self.current_songs:
            self.reset()
            return
        ids = [song["id"] for song in self.current_songs]
        self.rebuild_tiles()
        if selected in ids:
            self.current_index = ids.index(selected)
            self.update_tiles()
        else:
            self.select_song(0)

    def rebuild_tiles(self) -> None:
        for tile in self.tiles:
            tile.hide()
            tile.deleteLater()
        self.tiles = []
        for index, song in enumerate(self.current_songs):
            thumbnail = str(song["thumbnail"] or "")
            image = (
                song_thumbnail_pixmap(song["title"], thumbnail, 232, 128)
                if thumbnail and Path(thumbnail).is_file() else None
            )
            details = f"{song['artist'] or 'Artista não informado'} • {format_time(song['duration_ms'] or 0)}"
            bpm = f"{song['bpm']:g}" if song["bpm"] else "—"
            tile = SongTile(index, song["title"], details, f"{bpm} BPM • Tom: {song['musical_key'] or '—'}", image)
            tile.clicked.connect(lambda i: self.select_song(i, scroll=False))
            tile.double_clicked.connect(self.play_song)
            self.song_row.addWidget(tile)
            self.tiles.append(tile)
        self.fit_tiles()

    def fit_tiles(self) -> None:
        """Em telas baixas os cards encolhem para sobrar altura ao mixer."""
        height = 96 if self.height() < 660 else 128
        for tile in self.tiles:
            tile.setFixedHeight(height)
        self.song_area.setFixedHeight(height + 16)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.fit_tiles()

    def update_tiles(self) -> None:
        for tile in self.tiles:
            active = tile.index == self.current_index
            tile.set_state(active, active and self.transport.is_playing())
        total = len(self.current_songs)
        self.song_counter.setText(f"{self.current_index + 1} de {total}" if total else "")

    def reset(self) -> None:
        self.cancel_countdown()
        self.release_pads()
        self.clear_ramp()
        self.finish_event()
        self.transport.load(None, 0)
        for player in (*self.pads.values(), self.loop_player):
            player.load(None)
        self.current_songs, self.current_sections = [], []
        self.current_index, self.song, self.signature = -1, None, ()
        self.custom_key, self.live_bpm = "", None
        self.remote_song_title = self.remote_bpm = None
        self.current_section_title = "Nenhuma seção"
        self.set_channel_visible("loop", False)
        self.set_channel_visible("fx", False)
        self.rebuild_tiles()
        self.rebuild_sections()
        self.timeline.set_track(0, [])
        self.stage_notes.hide()
        self.update_tiles()
        self.update_key_bpm()

    def play_song(self, index: int) -> None:
        self.select_song(index, scroll=False)
        if index == self.current_index and not self.transport.is_playing():
            self.start_playback()

    def select_song(self, index: int, scroll: bool = True) -> None:
        if not 0 <= index < len(self.current_songs):
            return
        # Clicar na música já carregada não reinicia o que está tocando.
        if self.song and index == self.current_index and self.current_songs[index]["id"] == self.song["id"]:
            return
        song = self.database.song(int(self.current_songs[index]["id"]))
        if not song:
            return
        self.cancel_countdown()
        self.finish_event()
        self.release_pads()
        self.loop_player.player.stop()
        self.transport.stop()
        self.clear_ramp()
        self.current_index = index
        if self.performance_run_id is not None:
            self.performance_event_id = self.database.start_performance_event(self.performance_run_id, song["id"])
            self.performance_event_started_ms = int(time.monotonic() * 1000)
        self.transpose_steps = 0
        self.live_bpm = None
        self.load_song_data(song)
        self.update_tiles()
        if scroll:  # rolar no clique atrapalharia o duplo clique
            self.song_area.ensureWidgetVisible(self.tiles[index])

    def step_song(self, direction: int) -> None:
        target = self.current_index + direction
        if 0 <= target < len(self.current_songs):
            self.select_song(target)

    def song_signature(self, song: Any) -> tuple:
        keys = ("title", "file_path", "bpm", "musical_key", "original_key", "loop_path", "loop_volume",
                "stage_notes")
        sections = tuple((row["name"], row["start_ms"]) for row in self.database.sections(song["id"]))
        return (
            *(song[key] for key in keys), sections,
            Path(str(song["file_path"])).is_file(),
        )

    def load_song_data(self, song: Any, reload_audio: bool = True) -> None:
        self.song = song
        self.signature = self.song_signature(song)
        self.current_sections = self.database.sections(song["id"])
        self.remote_song_title = song["title"]

        original = song["original_key"] or song["musical_key"] or ""
        self.custom_key = song["musical_key"] or original

        duration = int(song["duration_ms"] or 0)
        if reload_audio:
            audio = Path(str(song["file_path"] or ""))
            audio_path = audio if audio.is_file() else None
            if not duration:
                last = self.current_sections[-1]["start_ms"] if self.current_sections else 0
                duration = max(last + 30_000, 180_000)
            self.transport.load(audio_path, duration)
            self.set_channel_visible("fx", audio_path is not None)

        loop_path = song["loop_path"] or ""
        self.set_channel_visible("loop", bool(loop_path))
        loop_file = loops.loop_file(loop_path) if loop_path else None
        self.loop_player.load(loop_file)
        if loop_path:
            if reload_audio:
                volume = song["loop_volume"]
                self.strips["loop"].fader.setValue(80 if volume is None else volume)
            self.strips["loop"].set_missing(loop_file is None, f"Loop não encontrado: {loop_path}")

        paths = {layer: pad_file(layer, self.custom_key) for layer in PAD_CHANNELS}
        resume_pads = self.pads_on
        if resume_pads and any(self.pads[layer].path != path for layer, path in paths.items()):
            self.release_pads()  # tom editado com o pad soando: troca com fade
        for layer, path in paths.items():
            self.pads[layer].load(path)
            self.strips[layer].set_missing(path is None, "Não há arquivo de pad para o tom desta música.")
        if resume_pads:
            self.play_pads()

        self.stage_notes.setText(f"Notas: {song['stage_notes']}" if song["stage_notes"] else "")
        self.stage_notes.setVisible(bool(song["stage_notes"]))
        self.rebuild_sections()
        self.timeline.set_track(
            self.transport.duration(), [(row["name"], row["start_ms"]) for row in self.current_sections]
        )
        self.update_key_bpm()
        self.apply_mix()
        self.on_position_changed(self.transport.position())
        if self.transport.is_playing():
            self.loop_player.play()
            self.sync_metronome()

    def reload_if_changed(self) -> None:
        """Aplica edições feitas em outras abas (loop, seções, MP3, BPM, tom)."""
        if not self.song:
            return
        song = self.database.song(int(self.song["id"]))
        if not song or self.song_signature(song) == self.signature:
            return
        audio = Path(str(song["file_path"]))
        audio_changed = str(song["file_path"]) != str(self.song["file_path"]) or (
            audio.is_file() != self.transport.has_audio
        )
        self.current_songs = self.database.setlist_songs(self.setlist_combo.currentData())
        self.rebuild_tiles()
        self.live_bpm = None
        self.load_song_data(song, reload_audio=audio_changed or not self.transport.is_playing())
        self.update_tiles()

    def refresh_song_metadata(self, song_id: int) -> None:
        if any(song["id"] == song_id for song in self.current_songs):
            self.reload_if_changed()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.reload_if_changed()

    def on_duration_found(self, duration_ms: int) -> None:
        if not self.song:
            return
        self.database.update_song_duration(int(self.song["id"]), duration_ms)
        self.timeline.set_track(duration_ms, self.timeline.sections)

    # ---------- seções ----------
    def rebuild_sections(self) -> None:
        while self.section_column.count():
            widget = self.section_column.takeAt(0).widget()
            if widget:
                widget.hide()
                widget.deleteLater()
        self.section_buttons = []
        self.active_section_index = -1
        for section in self.current_sections:
            control = button(f"{section['name']}\nInício: {format_time(section['start_ms'])}")
            control.clicked.connect(lambda _=False, start=section["start_ms"]: self.seek(start))
            self.section_column.addWidget(control)
            self.section_buttons.append(control)
        if not self.current_sections:
            self.section_column.addWidget(label("Nenhuma seção. Adicione na aba Marcadores.", "muted"))
        self.highlight_section(self.section_at(0))

    def section_at(self, position_ms: int) -> int:
        active = 0 if self.current_sections else -1
        for index, section in enumerate(self.current_sections):
            if position_ms >= section["start_ms"]:
                active = index
        return active

    def highlight_section(self, active: int) -> None:
        if active == self.active_section_index or len(self.section_buttons) != len(self.current_sections):
            return
        self.active_section_index = active
        for index, control in enumerate(self.section_buttons):
            color = section_color(self.current_sections[index]["name"])
            background = color if index == active else "#20252d"
            control.setStyleSheet(
                f"QPushButton {{ background: {background}; border: 2px solid {color}; border-radius: 8px; "
                "text-align: left; padding: 7px 12px; color: white; font-weight: 700; }"
            )
        if active >= 0:
            self.current_section_title = self.current_sections[active]["name"]
            self.section_area.ensureWidgetVisible(self.section_buttons[active])

    def navigate_section(self, direction: int) -> None:
        if not self.current_sections:
            return
        position = self.transport.position()
        starts = [section["start_ms"] for section in self.current_sections]
        if direction > 0:
            target = next((start for start in starts if start > position + 500), starts[-1])
        else:
            previous = [start for start in starts if start < position - 500]
            target = previous[-1] if previous else starts[0]
        self.seek(target)

    def seek(self, position_ms: int) -> None:
        # Atualiza a seção antes, para o "Loop seção" não puxar o salto de volta.
        self.highlight_section(self.section_at(position_ms))
        self.transport.seek(position_ms)

    def set_loop_section(self, enabled: bool) -> None:
        self.loop_section = enabled

    # ---------- transporte ----------
    def start_playback(self) -> None:
        self.play_button.setChecked(self.transport.is_playing())
        if self.countdown_active or not self.song:
            return
        self.play_pads()
        if self.countin_switch.isChecked() and self.transport.position() <= 250:
            self.countdown_active = True
            bpm = self.current_song_bpm()
            beat = max(100, int(60000 / bpm)) if bpm else 800
            self.sync_metronome()
            self.countdown_overlay.setGeometry(self.window().rect())
            self.countdown_overlay.start(beat * 2)
            return
        self.transport.play()

    def finish_countdown(self) -> None:
        self.countdown_active = False
        self.transport.seek(0)
        self.transport.play()

    def cancel_countdown(self) -> None:
        if self.countdown_active:
            self.countdown_active = False
            self.countdown_overlay.cancel()
            self.metronome_timer.stop()

    def pause(self) -> None:
        self.cancel_countdown()
        self.transport.pause()

    def stop(self) -> None:
        self.cancel_countdown()
        self.transport.stop()
        self.loop_player.player.stop()
        self.metronome_timer.stop()
        self.release_pads()
        self.clear_ramp()
        self.highlight_section(self.section_at(0))

    def toggle_play_pause(self) -> None:
        if self.transport.is_playing() or self.countdown_active:
            self.pause()
        else:
            self.start_playback()

    def on_playing_changed(self, playing: bool) -> None:
        self.remote_playing = playing
        self.play_button.setChecked(playing)
        if playing:
            self.loop_player.play()
            self.sync_metronome()
        else:
            self.loop_player.player.pause()
            self.metronome_timer.stop()
        self.update_tiles()

    def on_position_changed(self, position_ms: int) -> None:
        self.current_position_ms = position_ms
        if self.loop_section and self.transport.is_playing() and self.active_section_index >= 0:
            following = self.current_sections[self.active_section_index + 1:]
            end = following[0]["start_ms"] if following else self.transport.duration()
            if position_ms >= end - 60:
                self.transport.seek(self.current_sections[self.active_section_index]["start_ms"])
                return
        self.timeline.set_position(position_ms)
        self.highlight_section(self.section_at(position_ms))

    # ---------- metrônomo, BPM e tom ----------
    def current_song_bpm(self) -> float | None:
        if self.live_bpm is not None:
            return self.live_bpm
        return float(self.song["bpm"]) if self.song and self.song["bpm"] else None

    def sync_metronome(self) -> None:
        bpm = self.current_song_bpm()
        if not bpm or bpm <= 0:
            self.metronome_timer.stop()
            return
        interval = max(100, int(60000 / bpm))
        if not self.metronome_timer.isActive():
            self.metronome_tick()
            self.metronome_timer.start(interval)
        elif self.metronome_timer.interval() != interval:
            self.metronome_timer.setInterval(interval)

    def metronome_tick(self) -> None:
        self.beat_indicator.setStyleSheet("color: #facc15; font-size: 18px;")
        QTimer.singleShot(110, lambda: self.beat_indicator.setStyleSheet("color: #475569; font-size: 18px;"))
        if self.mixer.gain("click") > 0:
            self.click_sounds[self.click_index].play()
            self.click_index = (self.click_index + 1) % len(self.click_sounds)

    def change_live_bpm(self, delta: int) -> None:
        current = self.current_song_bpm()
        if current is None:
            return
        self.live_bpm = max(20.0, min(300.0, current + delta))
        self.update_key_bpm()
        if self.metronome_timer.isActive():
            self.sync_metronome()

    def change_transposition(self, steps: int) -> None:
        self.transpose_steps = max(-12, min(12, self.transpose_steps + steps))
        self.update_key_bpm()

    def update_key_bpm(self) -> None:
        key = transpose_chord(self.custom_key, self.transpose_steps) if self.custom_key else "—"
        shift = f" ({self.transpose_steps:+d})" if self.transpose_steps else ""
        bpm = self.current_song_bpm()
        self.remote_bpm = bpm
        self.key_label.setText(f"Tom: {key}{shift}")
        self.bpm_label.setText(f"BPM: {bpm:g}" if bpm else "BPM: —")

    # ---------- controle remoto, atalhos e encerramento ----------
    def remote_state(self) -> dict[str, Any]:
        return {
            "song": self.remote_song_title,
            "position_ms": self.current_position_ms,
            "section": self.current_section_title,
            "key": self.custom_key or None,
            "bpm": self.remote_bpm,
            "playing": self.remote_playing,
        }

    def handle_remote_action(self, action: str) -> None:
        callback = {
            "play": self.start_playback,
            "pause": self.pause,
            "stop": self.stop,
            "next-section": lambda: self.navigate_section(1),
            "previous-section": lambda: self.navigate_section(-1),
            "next-song": lambda: self.step_song(1),
            "previous-song": lambda: self.step_song(-1),
        }.get(action)
        if callback:
            callback()

    def navigate_song_on_double_press(self, direction: int) -> None:
        now = time.monotonic()
        if now - self.last_horizontal_key <= 0.35:
            self.step_song(direction)
            self.last_horizontal_key = 0.0
        else:
            self.last_horizontal_key = now

    def finish_event(self) -> None:
        if self.performance_event_id is not None:
            elapsed = max(0, int(time.monotonic() * 1000) - self.performance_event_started_ms)
            self.database.finish_performance_event(self.performance_event_id, elapsed)
            self.performance_event_id = None

    def shutdown(self) -> None:
        self.cancel_countdown()
        self.transport.stop()
        for player in (*self.pads.values(), *(pad for _, pad in self.releasing), self.loop_player):
            player.player.stop()
        if self.remote_server is not None:
            self.remote_server.close()
            self.remote_server = None
        self.finish_event()
        if self.performance_run_id is not None:
            elapsed = max(0, int(time.monotonic() * 1000) - self.performance_started_ms)
            self.database.finish_performance(self.performance_run_id, elapsed)
            self.performance_run_id = None
