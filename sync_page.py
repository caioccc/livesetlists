from __future__ import annotations

import datetime
from typing import Any

from PySide6.QtCore import QObject, QSize, Qt, QThread, QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

try:
    from .common import format_time, icon_button, make_icon, set_search_icon
    from .sync_server import SyncServer
except ImportError:
    from common import format_time, icon_button, make_icon, set_search_icon
    from sync_server import SyncServer

SURFACE = "#16181d"
SURFACE_ALT = "#1b1e24"
SURFACE_SELECTED = "#132420"
BORDER = "#2c2f37"
BORDER_LIGHT = "#3c4049"
TEXT = "#f4f4f5"
MUTED = "#94a3b8"
SUBTLE = "#71717a"
TEAL = "#00BFA5"
TEAL_HOVER = "#14d4b8"
AMBER = "#fbbf24"
AMBER_BG = "#241d10"
AMBER_BORDER = "#5c4418"
GREEN = "#22c55e"
GREEN_BG = "#12241a"
GREEN_BORDER = "#215c38"

STAGES = (
    ("setlists", "Setlists"),
    ("chords", "Cifras & Acordes"),
    ("markers", "Marcadores & Seções"),
    ("mp3", "Áudios MP3"),
    ("loops", "Loops"),
    ("metadata", "Metadados"),
)

CARD_STYLE = """
QFrame#SyncColumn {
    background-color: #141519;
    border: 1px solid #2c2f37;
    border-radius: 12px;
}
QFrame#SyncColumn QLabel { background: transparent; border: none; }
QFrame#SyncCard {
    background-color: #16181d;
    border: 1px solid #2c2f37;
    border-radius: 10px;
}
QFrame#SyncCard:hover { border-color: #4b5563; }
QFrame#SyncCard[selected="true"] {
    background-color: #132420;
    border: 1px solid #00BFA5;
}
QFrame#SyncCard[locked="true"] { background-color: #141519; border-color: #27272a; }
QFrame#SyncCard QLabel { background: transparent; border: none; }
QCheckBox#SyncCardCheck { spacing: 0; background: transparent; border: none; }
QCheckBox#SyncCardCheck::indicator { width: 18px; height: 18px; }
QCheckBox#SyncCardCheck::indicator:unchecked {
    background: #24262c;
    border: 2px solid #858995;
    border-radius: 4px;
}
QCheckBox#SyncCardCheck::indicator:checked {
    background: #00BFA5;
    border: 2px solid #5eead4;
    border-radius: 4px;
}
QCheckBox#SyncCardCheck:disabled::indicator:checked { background: #2c6b61; border-color: #3c7d73; }
QCheckBox#SyncCardCheck:disabled::indicator:unchecked { background: #202126; border-color: #3f3f46; }
QFrame#SyncMetricCard {
    background-color: #16181d;
    border: 1px solid #2c2f37;
    border-radius: 10px;
}
QFrame#SyncMetricCard QLabel { background: transparent; border: none; }
QFrame#SyncStatusCard {
    background-color: #16181d;
    border: 1px solid #2c2f37;
    border-radius: 10px;
}
QFrame#SyncStatusCard QLabel { background: transparent; border: none; }
QFrame#SyncAlertCard {
    background-color: #241d10;
    border: 1px solid #5c4418;
    border-radius: 10px;
}
QFrame#SyncAlertCard QLabel { background: transparent; border: none; }
QFrame#SyncAlertCard[empty="true"] {
    background-color: #12241a;
    border: 1px solid #215c38;
}
QFrame#SyncProgressBanner {
    background-color: #122420;
    border: 1px solid #00BFA5;
    border-radius: 12px;
}
QFrame#SyncProgressBanner QLabel { background: transparent; border: none; }
QFrame#SyncSuccessBanner {
    background-color: #12241a;
    border: 1px solid #22c55e;
    border-radius: 12px;
}
QFrame#SyncSuccessBanner QLabel { background: transparent; border: none; }
QFrame#SyncStageChip {
    background-color: #1b1e24;
    border: 1px solid #343842;
    border-radius: 12px;
}
QFrame#SyncStageChip[state="done"] {
    background-color: #12241a;
    border: 1px solid #215c38;
}
QFrame#SyncStageChip[state="active"] {
    background-color: #132420;
    border: 1px solid #00BFA5;
}
QFrame#SyncStageChip QLabel { background: transparent; border: none; }
QFrame#SyncFooterBar {
    background-color: #141519;
    border: 1px solid #272a31;
    border-radius: 8px;
}
QFrame#SyncFooterBar QLabel { background: transparent; border: none; }
QFrame#SyncTabBadge {
    background-color: #191b20;
    border: 1px solid #2c2f37;
    border-radius: 12px;
}
QFrame#SyncTabBadge[active="true"] {
    background-color: #132420;
    border: 1px solid #00BFA5;
}
QFrame#SyncTabBadge QLabel { background: transparent; border: none; }
QPushButton#SyncPrimaryButton {
    background-color: #00BFA5;
    color: #09090b;
    font-size: 14px;
    font-weight: 700;
    border: none;
    border-radius: 9px;
    padding: 12px 16px;
}
QPushButton#SyncPrimaryButton:hover { background-color: #14d4b8; }
QPushButton#SyncPrimaryButton:disabled {
    background-color: #27272a;
    color: #71717a;
}
QPushButton#SyncSecondaryButton {
    background: transparent;
    color: #cbd5e1;
    border: 1px solid #3c4049;
    border-radius: 7px;
    padding: 6px 11px;
}
QPushButton#SyncSecondaryButton:hover { border-color: #00BFA5; color: #f8fafc; }
QPushButton#SyncSecondaryButton:disabled { color: #52525b; border-color: #27272a; }
QLineEdit#SyncFilter {
    background: #1b1d22;
    border: 1px solid #3c4049;
    border-radius: 7px;
    padding: 6px 10px;
    color: #fafafa;
}
"""


def icon_label(name: str, color: str = TEXT, size: int = 16) -> QLabel:
    label = QLabel()
    label.setPixmap(make_icon(name, color, size).pixmap(size, size))
    label.setStyleSheet("border: none; background: transparent;")
    label.setFixedSize(size, size)
    return label


def format_timestamp(value: Any) -> str:
    if value is None or value == "":
        return "—"
    if isinstance(value, (int, float)):
        moment = datetime.datetime.fromtimestamp(value)
    elif isinstance(value, str):
        try:
            moment = datetime.datetime.fromisoformat(value)
        except ValueError:
            return value
    else:
        return "—"
    return moment.strftime("%d/%m %H:%M")


def format_duration(milliseconds: int) -> str:
    return format_time(int(milliseconds or 0))


class SyncSetlistCard(QFrame):
    toggled = Signal(int, bool)

    def __init__(self, stats: dict[str, Any], completed: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setlist_id = int(stats["id"])
        self.setObjectName("SyncCard")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(78)
        self.completed = completed

        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 11, 14, 11)
        layout.setSpacing(12)

        self.checkbox = QCheckBox()
        self.checkbox.setObjectName("SyncCardCheck")
        self.checkbox.setChecked(bool(stats["selected"]))
        self.checkbox.toggled.connect(self._on_check)
        layout.addWidget(self.checkbox)

        info = QVBoxLayout()
        info.setSpacing(4)
        self.name_label = QLabel(str(stats["name"]))
        self.name_label.setStyleSheet(f"color: {TEXT}; font-size: 14px; font-weight: 700;")
        info.addWidget(self.name_label)
        updated = format_timestamp(stats.get("updated_at"))
        self.meta_label = QLabel(
            f"{int(stats['song_count'])} músicas • {format_duration(stats['duration_ms'])} "
            f"• Atualizado: {updated}"
        )
        self.meta_label.setStyleSheet(f"color: {MUTED}; font-size: 11px;")
        info.addWidget(self.meta_label)
        layout.addLayout(info, 1)

        self.badge = QLabel()
        self.badge.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight)
        self.badge.setProperty("mp3_ready", int(stats["mp3_ready"]))
        self.badge.setProperty("mp3_missing", int(stats["mp3_missing"]))
        self.badge.setProperty("song_count", int(stats["song_count"]))
        layout.addWidget(self.badge)
        self.apply_state(bool(stats["selected"]), completed)

    def _on_check(self, checked: bool) -> None:
        self.apply_state(checked, self.completed)
        self.toggled.emit(self.setlist_id, checked)

    def apply_state(self, selected: bool, completed: bool = False, locked: bool = False) -> None:
        self.completed = completed
        self.checkbox.blockSignals(True)
        self.checkbox.setChecked(selected)
        self.checkbox.blockSignals(False)
        self.setProperty("selected", selected)
        self.setProperty("locked", locked)
        self.style().unpolish(self)
        self.style().polish(self)
        if completed and selected:
            self.badge.setText("  Sincronizado")
            self.badge.setStyleSheet(f"color: {GREEN}; font-size: 11px; font-weight: 700;")
        elif int(self.badge.property("mp3_missing") or 0) > 0:
            self.badge.setText(f"{int(self.badge.property('mp3_ready') or 0)}/{int(self.badge.property('song_count') or 0)} MP3")
            self.badge.setStyleSheet(f"color: {AMBER}; font-size: 11px; font-weight: 600;")
        else:
            self.badge.setText(f"{int(self.badge.property('mp3_ready') or 0)}/{int(self.badge.property('song_count') or 0)} MP3")
            self.badge.setStyleSheet(f"color: {MUTED}; font-size: 11px; font-weight: 600;")

    def set_stats(self, stats: dict[str, Any], completed: bool, locked: bool) -> None:
        self.name_label.setText(str(stats["name"]))
        self.meta_label.setText(
            f"{int(stats['song_count'])} músicas • {format_duration(stats['duration_ms'])} "
            f"• Atualizado: {format_timestamp(stats.get('updated_at'))}"
        )
        self.badge.setProperty("mp3_ready", int(stats["mp3_ready"]))
        self.badge.setProperty("mp3_missing", int(stats["mp3_missing"]))
        self.badge.setProperty("song_count", int(stats["song_count"]))
        self.apply_state(bool(stats["selected"]), completed, locked)

    def set_locked(self, locked: bool) -> None:
        self.checkbox.setEnabled(not locked)
        self.setProperty("locked", locked)
        self.style().unpolish(self)
        self.style().polish(self)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.checkbox.isEnabled():
            child = self.childAt(event.pos())
            if child is not self.checkbox:
                self.checkbox.setChecked(not self.checkbox.isChecked())
        super().mousePressEvent(event)


class SyncMetricCard(QFrame):
    def __init__(self, title: str, value: str, subtitle: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("SyncMetricCard")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(3)
        self.title_label = QLabel(title.upper())
        self.title_label.setStyleSheet(f"color: {SUBTLE}; font-size: 10px; font-weight: 700;")
        self.value_label = QLabel(value)
        self.value_label.setStyleSheet(f"color: {TEAL}; font-size: 23px; font-weight: 700;")
        self.subtitle_label = QLabel(subtitle)
        self.subtitle_label.setStyleSheet(f"color: {MUTED}; font-size: 11px;")
        self.set_values(value, subtitle)

    def set_values(self, value: str, subtitle: str, color: str = TEAL) -> None:
        self.value_label.setText(value)
        self.value_label.setStyleSheet(f"color: {color}; font-size: 23px; font-weight: 700;")
        self.subtitle_label.setText(subtitle)


class SyncTabletStatusCard(QFrame):
    check_requested = Signal()
    pair_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("SyncStatusCard")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(8)

        header = QHBoxLayout()
        header.setSpacing(10)
        self.dot = QLabel()
        self.dot.setFixedSize(10, 10)
        self.dot.setStyleSheet(f"background-color: {SUBTLE}; border-radius: 5px;")
        self.title_label = QLabel("AGUARDANDO TABLET")
        self.title_label.setStyleSheet(f"color: {TEXT}; font-size: 12px; font-weight: 700;")
        header.addWidget(self.dot)
        header.addWidget(self.title_label, 1)
        header.addWidget(icon_label("tablet", MUTED, 18))
        layout.addLayout(header)

        self.detail_label = QLabel("Servidor pronto na rede local")
        self.detail_label.setStyleSheet(f"color: {MUTED}; font-size: 12px;")
        layout.addWidget(self.detail_label)

        self.hint_label = QLabel("Pareie o tablet via QR code para iniciar a sincronização.")
        self.hint_label.setStyleSheet(f"color: {SUBTLE}; font-size: 11px;")
        self.hint_label.setWordWrap(True)
        layout.addWidget(self.hint_label)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        check_button = QPushButton("Verificar conexão")
        check_button.setObjectName("SyncSecondaryButton")
        check_button.clicked.connect(self.check_requested.emit)
        pair_button = QPushButton("Parear via QR")
        pair_button.setObjectName("SyncSecondaryButton")
        pair_button.clicked.connect(self.pair_requested.emit)
        actions.addWidget(check_button)
        actions.addWidget(pair_button)
        actions.addStretch()
        layout.addLayout(actions)

    def update_status(self, snapshot: dict[str, Any] | None, check_result: dict[str, Any] | None = None) -> None:
        snapshot = snapshot or {}
        ip = snapshot.get("last_client_ip")
        last_seen = snapshot.get("last_seen_at")
        syncing = snapshot.get("status") == "syncing"
        connected = bool(ip and last_seen and (datetime.datetime.now().timestamp() - float(last_seen)) < 900)
        if syncing:
            self.dot.setStyleSheet(f"background-color: {TEAL}; border-radius: 5px;")
            self.title_label.setText("TABLET SINCRONIZANDO")
            self.title_label.setStyleSheet(f"color: {TEAL}; font-size: 12px; font-weight: 700;")
            self.detail_label.setText(f"Tablet Android • IP: {ip}" if ip else "Tablet Android • transferência ativa")
            self.hint_label.setText("Aguardando o tablet concluir o download da biblioteca.")
        elif connected:
            self.dot.setStyleSheet(f"background-color: {GREEN}; border-radius: 5px;")
            self.title_label.setText("TABLET CONECTADO • ANDROID")
            self.title_label.setStyleSheet(f"color: {GREEN}; font-size: 12px; font-weight: 700;")
            self.detail_label.setText(f"IP: {ip} • Última atividade: {format_timestamp(last_seen)}")
            self.hint_label.setText("Pareado e pronto para sincronizar na mesma rede Wi-Fi.")
        elif ip:
            self.dot.setStyleSheet(f"background-color: {AMBER}; border-radius: 5px;")
            self.title_label.setText("TABLET PAREADO • ANDROID")
            self.title_label.setStyleSheet(f"color: {AMBER}; font-size: 12px; font-weight: 700;")
            self.detail_label.setText(f"IP: {ip} • Última atividade: {format_timestamp(last_seen)}")
            self.hint_label.setText("Inicie a sincronização no tablet para atualizar a biblioteca.")
        else:
            self.dot.setStyleSheet(f"background-color: {SUBTLE}; border-radius: 5px;")
            self.title_label.setText("AGUARDANDO TABLET")
            self.title_label.setStyleSheet(f"color: {TEXT}; font-size: 12px; font-weight: 700;")
            self.detail_label.setText("Servidor pronto na rede local")
            self.hint_label.setText("Pareie o tablet via QR code para iniciar a sincronização.")
        if check_result is not None:
            if check_result.get("ok"):
                info = check_result.get("info") or {}
                self.hint_label.setText(
                    f"Conexão local OK ({check_result.get('latency_ms', 0)} ms) • "
                    f"{info.get('songs', 0)} músicas e {info.get('setlists', 0)} setlists no servidor."
                )
            else:
                self.hint_label.setText(f"Falha ao testar servidor: {check_result.get('error', 'erro desconhecido')}")


class SyncMissingAudioCard(QFrame):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("SyncAlertCard")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(6)

        header = QHBoxLayout()
        header.setSpacing(8)
        self.icon = icon_label("alert", AMBER, 16)
        self.title_label = QLabel("Músicas sem MP3 local (Sem canal FX no tablet)")
        self.title_label.setStyleSheet(f"color: {AMBER}; font-size: 12px; font-weight: 700;")
        header.addWidget(self.icon)
        header.addWidget(self.title_label, 1)
        layout.addLayout(header)

        self.description = QLabel(
            "Estas músicas seguem para o tablet sem áudio MP3 e, portanto, sem o canal FX."
        )
        self.description.setStyleSheet(f"color: #e2c98d; font-size: 11px;")
        self.description.setWordWrap(True)
        layout.addWidget(self.description)

        self.tracks_label = QLabel()
        self.tracks_label.setStyleSheet(f"color: {TEXT}; font-size: 11px;")
        self.tracks_label.setWordWrap(True)
        layout.addWidget(self.tracks_label)

        self.note_label = QLabel("Cifras, tom, BPM e marcadores são sincronizados normalmente.")
        self.note_label.setStyleSheet(f"color: {MUTED}; font-size: 10px;")
        layout.addWidget(self.note_label)

    def update_missing(self, titles: list[str]) -> None:
        empty = not titles
        self.setProperty("empty", empty)
        self.style().unpolish(self)
        self.style().polish(self)
        if empty:
            self.icon.setPixmap(make_icon("check-circle", GREEN, 16).pixmap(16, 16))
            self.title_label.setText("Todos os MP3s selecionados estão disponíveis")
            self.title_label.setStyleSheet(f"color: {GREEN}; font-size: 12px; font-weight: 700;")
            self.description.setText("Nenhuma pendência de áudio local para as setlists marcadas.")
            self.tracks_label.setText("")
            self.note_label.setText("As músicas seguem com MP3 e canal FX completo no tablet.")
        else:
            self.icon.setPixmap(make_icon("alert", AMBER, 16).pixmap(16, 16))
            self.title_label.setText("Músicas sem MP3 local (Sem canal FX no tablet)")
            self.title_label.setStyleSheet(f"color: {AMBER}; font-size: 12px; font-weight: 700;")
            self.description.setText(
                "Estas músicas seguem para o tablet sem áudio MP3 e, portanto, sem o canal FX."
            )
            preview = "\n".join(f"• {title}" for title in titles[:6])
            if len(titles) > 6:
                preview += f"\n• ... e mais {len(titles) - 6}"
            self.tracks_label.setText(preview)
            self.note_label.setText("Cifras, tom, BPM e marcadores são sincronizados normalmente.")


class SyncStageChip(QFrame):
    def __init__(self, name: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("SyncStageChip")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setProperty("state", "pending")
        self.name = name
        layout = QHBoxLayout(self)
        layout.setContentsMargins(9, 4, 9, 4)
        layout.setSpacing(5)
        self.icon = icon_label("clock", SUBTLE, 11)
        self.label = QLabel(name)
        self.label.setStyleSheet(f"color: {MUTED}; font-size: 10px; font-weight: 600;")
        layout.addWidget(self.icon)
        layout.addWidget(self.label)

    def set_state(self, state: str) -> None:
        self.setProperty("state", state)
        self.style().unpolish(self)
        self.style().polish(self)
        if state == "done":
            self.icon.setPixmap(make_icon("check", GREEN, 11).pixmap(11, 11))
            self.label.setStyleSheet(f"color: {GREEN}; font-size: 10px; font-weight: 600;")
        elif state == "active":
            self.icon.setPixmap(make_icon("refresh", TEAL, 11).pixmap(11, 11))
            self.label.setStyleSheet(f"color: {TEAL}; font-size: 10px; font-weight: 700;")
        else:
            self.icon.setPixmap(make_icon("clock", SUBTLE, 11).pixmap(11, 11))
            self.label.setStyleSheet(f"color: {MUTED}; font-size: 10px; font-weight: 600;")


class SyncProgressBanner(QFrame):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("SyncProgressBanner")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 13, 16, 13)
        layout.setSpacing(8)

        top = QHBoxLayout()
        title_box = QVBoxLayout()
        title_box.setSpacing(2)
        title = QLabel("Sincronizando em andamento...")
        title.setStyleSheet(f"color: {TEAL}; font-size: 14px; font-weight: 700;")
        subtitle = QLabel("Transferindo biblioteca para o tablet Android via Wi-Fi")
        subtitle.setStyleSheet(f"color: {MUTED}; font-size: 11px;")
        title_box.addWidget(title)
        title_box.addWidget(subtitle)
        top.addLayout(title_box, 1)
        self.percent_label = QLabel("0%")
        self.percent_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.percent_label.setStyleSheet(f"color: {TEAL}; font-size: 22px; font-weight: 700;")
        top.addWidget(self.percent_label)
        layout.addLayout(top)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedHeight(9)
        self.progress_bar.setStyleSheet(
            "QProgressBar { background: #23262e; border: none; border-radius: 4px; }"
            f"QProgressBar::chunk {{ background-color: {TEAL}; border-radius: 4px; }}"
        )
        layout.addWidget(self.progress_bar)

        self.detail_label = QLabel("Preparando transferência...")
        self.detail_label.setStyleSheet(f"color: {TEXT}; font-size: 11px;")
        layout.addWidget(self.detail_label)

        chips = QGridLayout()
        chips.setSpacing(6)
        self.chips: dict[str, SyncStageChip] = {}
        for index, (key, text) in enumerate(STAGES):
            chip = SyncStageChip(text)
            self.chips[key] = chip
            chips.addWidget(chip, index // 3, index % 3)
        layout.addLayout(chips)
        self.hide()

    def update_progress(self, active: dict[str, Any] | None) -> None:
        active = active or {}
        progress = max(0, min(100, int(active.get("progress") or 0)))
        self.percent_label.setText(f"{progress}%")
        self.progress_bar.setValue(progress)
        self.detail_label.setText(str(active.get("detail") or "Transferindo dados para o tablet"))
        stage_order = [key for key, _ in STAGES]
        current = str(active.get("stage") or "setlists")
        if current in ("setlists", "chords", "markers"):
            active_index = 0
            done_until = -1
        elif current == "mp3":
            active_index = 3
            done_until = 2
        elif current == "loops":
            active_index = 4
            done_until = 3
        else:
            active_index = 5
            done_until = 4
        for index, key in enumerate(stage_order):
            if index <= done_until:
                self.chips[key].set_state("done")
            elif index == active_index:
                self.chips[key].set_state("active")
            else:
                self.chips[key].set_state("pending")


class SyncSuccessBanner(QFrame):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("SyncSuccessBanner")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(12)
        layout.addWidget(icon_label("check-circle", GREEN, 22))
        text = QVBoxLayout()
        text.setSpacing(2)
        self.title_label = QLabel("Sincronização concluída com sucesso!")
        self.title_label.setStyleSheet(f"color: {GREEN}; font-size: 13px; font-weight: 700;")
        self.detail_label = QLabel()
        self.detail_label.setStyleSheet(f"color: {TEXT}; font-size: 11px;")
        self.summary_label = QLabel()
        self.summary_label.setStyleSheet(f"color: {MUTED}; font-size: 11px;")
        text.addWidget(self.title_label)
        text.addWidget(self.detail_label)
        text.addWidget(self.summary_label)
        layout.addLayout(text, 1)
        self.hide()

    def show_summary(self, last_sync: dict[str, Any] | None) -> None:
        last_sync = last_sync or {}
        timestamp = format_timestamp(last_sync.get("finished_at"))
        self.detail_label.setText(f"Última sincronização: {timestamp} • Status: 100% atualizado")
        self.summary_label.setText(
            f"{int(last_sync.get('setlists') or 0)} setlists • "
            f"{int(last_sync.get('songs') or 0)} músicas • "
            f"{int(last_sync.get('chords') or 0)} cifras & tom • "
            f"{int(last_sync.get('markers') or 0)} marcadores • "
            f"{int(last_sync.get('audio_downloads') or 0)} arquivos MP3 transferidos"
        )
        self.show()


class SyncFooterBar(QFrame):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("SyncFooterBar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 7, 14, 7)
        layout.setSpacing(10)
        self.server_label = QLabel()
        self.server_label.setStyleSheet(f"color: {MUTED}; font-size: 10px;")
        layout.addWidget(self.server_label, 1)
        self.device_label = QLabel()
        self.device_label.setStyleSheet(f"color: {SUBTLE}; font-size: 10px;")
        layout.addWidget(self.device_label)
        self.check_button = QPushButton("Verificar conexão")
        self.check_button.setObjectName("SyncSecondaryButton")
        self.check_button.setStyleSheet(
            f"QPushButton#SyncSecondaryButton {{ padding: 3px 9px; font-size: 10px; }}"
        )
        layout.addWidget(self.check_button)

    def update_footer(self, snapshot: dict[str, Any] | None) -> None:
        snapshot = snapshot or {}
        if snapshot.get("server_ok", True):
            token = str(snapshot.get("token") or "")
            masked = f"{token[:4]}••••{token[-4:]}" if len(token) > 8 else "••••"
            self.server_label.setText(
                f"Servidor de sincronização ativo na porta {snapshot.get('port', '—')} "
                f"• IP {snapshot.get('ip', '—')} • Token: {masked}"
            )
        else:
            self.server_label.setText("Servidor de sincronização indisponível")
        if snapshot.get("status") == "syncing":
            self.device_label.setText("Sincronizando com tablet")
        elif snapshot.get("last_client_ip"):
            self.device_label.setText(f"Pareado • {snapshot['last_client_ip']}")
        else:
            self.device_label.setText("Aguardando pareamento")


class SyncTabBadge(QFrame):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("SyncTabBadge")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setProperty("active", False)
        self.setStyleSheet(
            """QFrame#SyncTabBadge {
                background-color: #191b20;
                border: 1px solid #2c2f37;
                border-radius: 12px;
            }
            QFrame#SyncTabBadge[active="true"] {
                background-color: #132420;
                border: 1px solid #00BFA5;
            }
            QFrame#SyncTabBadge QLabel { background: transparent; border: none; }"""
        )
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 3, 10, 3)
        layout.setSpacing(6)
        self.dot = QLabel()
        self.dot.setFixedSize(7, 7)
        self.dot.setStyleSheet(f"background-color: {SUBTLE}; border-radius: 4px;")
        self.label = QLabel("TABLET • AGUARDANDO")
        self.label.setStyleSheet(f"color: {SUBTLE}; font-size: 10px; font-weight: 700;")
        layout.addWidget(self.dot)
        layout.addWidget(self.label)

    def update_badge(self, snapshot: dict[str, Any] | None) -> None:
        snapshot = snapshot or {}
        active = snapshot.get("status") == "syncing"
        ip = snapshot.get("last_client_ip")
        self.setProperty("active", active)
        self.style().unpolish(self)
        self.style().polish(self)
        if active:
            self.dot.setStyleSheet(f"background-color: {TEAL}; border-radius: 4px;")
            self.label.setText(
                f"SINCRONIZANDO COM TABLET (IP: {ip})" if ip else "SINCRONIZANDO COM TABLET"
            )
            self.label.setStyleSheet(f"color: {TEAL}; font-size: 10px; font-weight: 700;")
        elif ip:
            self.dot.setStyleSheet(f"background-color: {GREEN}; border-radius: 4px;")
            self.label.setText(f"TABLET PAREADO • {ip}")
            self.label.setStyleSheet(f"color: {GREEN}; font-size: 10px; font-weight: 700;")
        else:
            self.dot.setStyleSheet(f"background-color: {SUBTLE}; border-radius: 4px;")
            self.label.setText("TABLET • AGUARDANDO")
            self.label.setStyleSheet(f"color: {SUBTLE}; font-size: 10px; font-weight: 700;")
        self.adjustSize()


class _ConnectionCheck(QObject):
    finished = Signal(dict)

    def __init__(self, server: SyncServer) -> None:
        super().__init__()
        self.server = server

    def run(self) -> None:
        self.finished.emit(self.server.check_connection())


class SyncPage(QWidget):
    sync_requested = Signal()
    sync_activity = Signal(dict)
    status_message = Signal(str)

    READY = "ready"
    SYNCING = "syncing"
    COMPLETED = "completed"

    def __init__(self, database: Any, server: SyncServer | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.database = database
        self.server = server
        self.state = self.READY
        self._completed_this_session = False
        self._last_snapshot: dict[str, Any] | None = None
        self._check_thread: QThread | None = None
        self._cards: dict[int, SyncSetlistCard] = {}
        self.setStyleSheet(CARD_STYLE)

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 10)
        root.setSpacing(10)

        self.progress_banner = SyncProgressBanner()
        self.success_banner = SyncSuccessBanner()
        root.addWidget(self.progress_banner)
        root.addWidget(self.success_banner)

        body = QHBoxLayout()
        body.setSpacing(12)
        body.addWidget(self._build_left_column(), 53)
        body.addWidget(self._build_right_column(), 47)
        root.addLayout(body, 1)
        root.addWidget(self._build_footer())

        self.poll_timer = QTimer(self)
        self.poll_timer.setInterval(1000)
        self.poll_timer.timeout.connect(self._poll_server)
        if self.server is not None:
            self.poll_timer.start()

        self.refresh()
        if self.server is not None:
            self._apply_snapshot(self.server.snapshot())

    def _build_left_column(self) -> QFrame:
        column = QFrame()
        column.setObjectName("SyncColumn")
        column.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        layout = QVBoxLayout(column)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)

        header = QHBoxLayout()
        header.setSpacing(10)
        title_box = QVBoxLayout()
        title_box.setSpacing(3)
        title = QLabel("Lista de sincronização")
        title.setStyleSheet(f"color: {TEXT}; font-size: 16px; font-weight: 700;")
        subtitle = QLabel(
            "Selecione as setlists que devem existir no tablet. "
            "A biblioteca do desktop permanece completa e nunca é apagada."
        )
        subtitle.setStyleSheet(f"color: {MUTED}; font-size: 11px;")
        subtitle.setWordWrap(True)
        title_box.addWidget(title)
        title_box.addWidget(subtitle)
        header.addLayout(title_box, 1)
        self.selection_count_label = QLabel()
        self.selection_count_label.setStyleSheet(f"color: {TEAL}; font-size: 11px; font-weight: 700;")
        self.selection_count_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop)
        header.addWidget(self.selection_count_label)
        layout.addLayout(header)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.select_all_button = QPushButton("Marcar todas")
        self.select_all_button.setObjectName("SyncSecondaryButton")
        self.select_all_button.clicked.connect(self.select_all)
        self.clear_all_button = QPushButton("Limpar todas")
        self.clear_all_button.setObjectName("SyncSecondaryButton")
        self.clear_all_button.clicked.connect(self.clear_all)
        self.filter_input = QLineEdit()
        self.filter_input.setObjectName("SyncFilter")
        self.filter_input.setPlaceholderText("Filtrar setlists...")
        set_search_icon(self.filter_input)
        self.filter_input.textChanged.connect(self._render_cards)
        actions.addWidget(self.select_all_button)
        actions.addWidget(self.clear_all_button)
        actions.addWidget(self.filter_input, 1)
        layout.addLayout(actions)

        self.cards_container = QWidget()
        self.cards_layout = QVBoxLayout(self.cards_container)
        self.cards_layout.setContentsMargins(0, 0, 4, 0)
        self.cards_layout.setSpacing(8)
        self.cards_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(self.cards_container)
        layout.addWidget(scroll, 1)
        return column

    def _build_right_column(self) -> QFrame:
        column = QFrame()
        column.setObjectName("SyncColumn")
        column.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        layout = QVBoxLayout(column)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)

        title = QLabel("Status e Sincronização do Tablet")
        title.setStyleSheet(f"color: {TEXT}; font-size: 16px; font-weight: 700;")
        layout.addWidget(title)

        self.tablet_card = SyncTabletStatusCard()
        self.tablet_card.check_requested.connect(self.check_connection)
        self.tablet_card.pair_requested.connect(self.sync_requested.emit)
        layout.addWidget(self.tablet_card)

        metrics = QHBoxLayout()
        metrics.setSpacing(10)
        self.songs_metric = SyncMetricCard("Músicas selecionadas", "0", "0 setlists marcadas")
        self.mp3_metric = SyncMetricCard("Arquivos MP3", "0 / 0", "0 pendentes")
        metrics.addWidget(self.songs_metric, 1)
        metrics.addWidget(self.mp3_metric, 1)
        layout.addLayout(metrics)

        self.missing_card = SyncMissingAudioCard()
        layout.addWidget(self.missing_card)

        layout.addStretch(1)

        self.sync_button = QPushButton("Sincronizar tablet")
        self.sync_button.setObjectName("SyncPrimaryButton")
        self.sync_button.setIcon(make_icon("refresh", "#09090b", 18))
        self.sync_button.clicked.connect(self._on_sync_clicked)
        layout.addWidget(self.sync_button)

        self.sync_hint = QLabel(
            "Abre o QR de pareamento; inicie a sincronização no tablet Android na mesma rede Wi-Fi."
        )
        self.sync_hint.setStyleSheet(f"color: {SUBTLE}; font-size: 10px;")
        self.sync_hint.setWordWrap(True)
        self.sync_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.sync_hint)

        self.cancel_button = QPushButton("Cancelar sincronização")
        self.cancel_button.setObjectName("SyncSecondaryButton")
        self.cancel_button.setEnabled(False)
        self.cancel_button.setToolTip(
            "O cancelamento da transferência deve ser feito no tablet Android."
        )
        self.cancel_button.hide()
        layout.addWidget(self.cancel_button)
        return column

    def _build_footer(self) -> SyncFooterBar:
        self.footer = SyncFooterBar()
        self.footer.check_button.clicked.connect(self.check_connection)
        return self.footer

    def refresh(self) -> None:
        stats = self.database.setlist_sync_stats()
        summary = self.database.sync_summary()
        completed = self.state == self.COMPLETED
        locked = self.state == self.SYNCING
        filter_text = self.filter_input.text().strip().casefold()
        visible_ids: set[int] = set()
        for item in stats:
            if filter_text and filter_text not in item["name"].casefold():
                continue
            visible_ids.add(int(item["id"]))
            card = self._cards.get(int(item["id"]))
            if card is None:
                card = SyncSetlistCard(item, completed)
                card.toggled.connect(self._on_card_toggled)
                self._cards[int(item["id"])] = card
                self.cards_layout.addWidget(card)
            else:
                card.badge.setProperty("mp3_ready", int(item["mp3_ready"]))
                card.badge.setProperty("mp3_missing", int(item["mp3_missing"]))
                card.badge.setProperty("song_count", int(item["song_count"]))
                card.set_stats(item, completed, locked)
            card.set_locked(locked)
        for setlist_id, card in list(self._cards.items()):
            if setlist_id not in visible_ids:
                self.cards_layout.removeWidget(card)
                card.deleteLater()
                del self._cards[setlist_id]

        self.selection_count_label.setText(
            f"{summary['setlists']} selecionadas de {summary['total_setlists']}"
        )
        self.songs_metric.set_values(
            str(summary["songs"]),
            f"{summary['setlists']} setlists marcadas",
        )
        percent = 100
        if summary["songs"] > 0:
            percent = round(summary["mp3_ready"] * 100 / summary["songs"])
        self.mp3_metric.set_values(
            f"{summary['mp3_ready']} / {summary['songs']}",
            f"{summary['mp3_missing']} pendentes • {percent}% prontos",
            AMBER if summary["mp3_missing"] else TEAL,
        )
        self.missing_card.update_missing(list(summary["missing_titles"]))
        self._update_controls()

    def _update_controls(self) -> None:
        locked = self.state == self.SYNCING
        self.select_all_button.setEnabled(not locked)
        self.clear_all_button.setEnabled(not locked)
        self.tablet_card.setEnabled(not locked)
        self.footer.check_button.setEnabled(not locked)
        self.sync_button.setEnabled(not locked)
        if locked:
            self.sync_button.setText("Sincronizando... Por favor, aguarde")
            self.cancel_button.show()
        else:
            self.sync_button.setText("Sincronizar tablet")
            self.cancel_button.hide()

    def _render_cards(self, *_: object) -> None:
        self.refresh()

    def _on_card_toggled(self, setlist_id: int, checked: bool) -> None:
        if self.state == self.SYNCING:
            return
        self.database.set_setlist_synchronized(setlist_id, checked)
        self.refresh()

    def select_all(self) -> None:
        if self.state == self.SYNCING:
            return
        for item in self.database.setlist_sync_stats():
            self.database.set_setlist_synchronized(int(item["id"]), True)
        self.refresh()

    def clear_all(self) -> None:
        if self.state == self.SYNCING:
            return
        for item in self.database.setlist_sync_stats():
            self.database.set_setlist_synchronized(int(item["id"]), False)
        self.refresh()

    def _on_sync_clicked(self) -> None:
        if self.state == self.SYNCING:
            return
        self.sync_requested.emit()

    def check_connection(self) -> None:
        if self.server is None:
            self.status_message.emit("Servidor de sincronização indisponível.")
            return
        self.footer.check_button.setEnabled(False)
        thread = QThread(self)
        worker = _ConnectionCheck(self.server)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.finished.connect(lambda result: self._on_check_finished(result, thread))
        worker.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        self._check_thread = thread
        thread.start()

    def _on_check_finished(self, result: dict[str, Any], thread: QThread) -> None:
        snapshot = self.server.snapshot() if self.server else None
        self.tablet_card.update_status(snapshot, result)
        self.footer.update_footer(snapshot)
        self.footer.check_button.setEnabled(self.state != self.SYNCING)
        if result.get("ok"):
            self.status_message.emit(
                f"Conexão do servidor OK ({result.get('latency_ms', 0)} ms)."
            )
        else:
            self.status_message.emit(f"Falha na verificação: {result.get('error')}")
        thread.quit()

    def _poll_server(self) -> None:
        if self.server is None:
            return
        self._apply_snapshot(self.server.snapshot())

    def _apply_snapshot(self, snapshot: dict[str, Any]) -> None:
        status = snapshot.get("status")
        if status == "syncing":
            if self.state != self.SYNCING:
                self.state = self.SYNCING
                self.success_banner.hide()
                self.refresh()
            self.progress_banner.update_progress(snapshot.get("active"))
            self.progress_banner.show()
            self._last_snapshot = snapshot
            self.sync_activity.emit(snapshot)
        elif self.state == self.SYNCING:
            self.state = self.COMPLETED
            self._completed_this_session = True
            self.progress_banner.hide()
            self.success_banner.show_summary(snapshot.get("last_sync"))
            self.refresh()
            self._last_snapshot = snapshot
            self.sync_activity.emit(snapshot)
        elif snapshot != self._last_snapshot:
            if self._completed_this_session and snapshot.get("last_sync"):
                self.success_banner.show_summary(snapshot["last_sync"])
            self._last_snapshot = snapshot
            self.sync_activity.emit(snapshot)
        self.tablet_card.update_status(snapshot)
        self.footer.update_footer(snapshot)

    def sizeHint(self) -> QSize:
        return QSize(1024, 640)
