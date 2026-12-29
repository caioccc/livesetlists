"""Catálogo de loops, preferências locais, marcadores JSON e abertura de pastas."""
from __future__ import annotations

import json
import math
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

SETTINGS_PATH = Path.home() / ".live-setlists" / "settings.json"
AUDIO_EXTENSIONS = {".wav", ".mp3", ".m4a"}  # mesmas extensões aceitas pelo Android
PREFIX = "sounds/loops/"  # caminho relativo à pasta assets do Android


def load_setting(key: str, default: Any = None) -> Any:
    try:
        return json.loads(SETTINGS_PATH.read_text(encoding="utf-8")).get(key, default)
    except (OSError, ValueError, AttributeError):
        return default


def save_setting(key: str, value: Any) -> None:
    try:
        data = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    data[key] = value
    SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    SETTINGS_PATH.write_text(json.dumps(data, indent=2), encoding="utf-8")


def loops_dir() -> Path | None:
    """Pasta escolhida pelo usuário, variável de ambiente ou projeto Android vizinho."""
    for chosen in (os.getenv("LIVE_SETLISTS_LOOPS_DIR"), load_setting("loops_dir")):
        if chosen and Path(chosen).is_dir():
            return Path(chosen)
    start = Path(sys.executable if getattr(sys, "frozen", False) else __file__).resolve()
    layouts = ("assets", "app/src/main/assets", "src/main/assets", "main/assets", "android/app/src/main/assets")
    for base in list(start.parents)[:4]:
        for layout in layouts:
            candidate = base / layout / "sounds" / "loops"
            if candidate.is_dir():
                return candidate
    return None


def loop_category(relative: Path) -> str:
    folder = "/".join(relative.parts[:-1])
    if re.search(r"(?<!\d)6\s*[-_./x]?\s*8(?!\d)", folder or relative.stem):
        return "6/8"
    return folder or "Geral / 4/4"


def loop_catalog() -> list[tuple[str, str, str]]:
    """Lista (categoria, nome, caminho em assets)."""
    root = loops_dir()
    if root is None:
        return []
    items = []
    for path in root.rglob("*"):
        if path.is_file() and path.suffix.lower() in AUDIO_EXTENSIONS:
            relative = path.relative_to(root)
            items.append((loop_category(relative), path.stem, PREFIX + relative.as_posix()))
    return sorted(items, key=lambda item: (item[0].casefold(), item[1].casefold()))


def loop_file(asset_path: str) -> Path | None:
    root = loops_dir()
    if root is None or not asset_path.startswith(PREFIX):
        return None
    path = root / asset_path[len(PREFIX):]
    return path if path.is_file() else None


def parse_time_ms(value: Any) -> int:
    seconds = -1.0
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        seconds = float(value)
    elif isinstance(value, str):
        match = re.fullmatch(r"\s*(\d+):([0-5]?\d(?:[.,]\d+)?)\s*", value)
        if match:
            seconds = int(match[1]) * 60 + float(match[2].replace(",", "."))
    if not math.isfinite(seconds) or seconds < 0:
        raise ValueError(f"tempo inválido: {value!r} (use mm:ss, mm:ss.ms ou segundos)")
    return round(seconds * 1000)


def parse_sections(payload: Any) -> list[tuple[str, int]]:
    items = payload.get("sections") if isinstance(payload, dict) else None
    if not isinstance(items, list) or not items:
        raise ValueError('O JSON precisa ter uma lista "sections" com ao menos um item.')
    result = []
    for number, item in enumerate(items, 1):
        name = item.get("name") if isinstance(item, dict) else None
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f'Seção {number}: falta o campo "name".')
        try:
            result.append((name.strip(), parse_time_ms(item.get("start_time"))))
        except ValueError as error:
            raise ValueError(f"Seção {number} ({name}): {error}") from None
    return sorted(result, key=lambda section: section[1])


def open_song_folder(file_path: str) -> str | None:
    """Abre a pasta do áudio. Retorna um aviso quando não for possível."""
    path = Path(file_path)
    if not path.parent.is_dir():
        return f"A pasta desta música ainda não existe:\n{path.parent}"
    if not path.is_file():
        return f"Esta música não tem áudio baixado:\n{path}\n\nUse “Baixar novamente”."
    try:
        if sys.platform == "win32":
            os.startfile(path.parent)  # abre no Explorer
        else:
            subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(path.parent)])
    except OSError as error:
        return f"Não foi possível abrir a pasta: {error}"
    return None
