from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

import requests

logger = logging.getLogger("live-setlists.chordify")

CHORDIFY_URL = "https://chordify.net/api/v2/songs/youtube:{}/chords?vocabulary=extended_inversions"
CHORDIFY_PAGE_URL = "https://chordify.net/chords/youtube:{}"
YOUTUBE_ID_PATTERN = re.compile(r"\[([A-Za-z0-9_-]{6,20})\]")

NOTE_MAP = {"Ds": "Eb", "Gs": "Ab", "As": "Bb"}
DEFAULT_HEADERS = {
    "Accept": "application/json,text/plain,*/*",
}

# Página pública (React Router) hidrata os acordes em
# `window.__staticRouterHydrationData`; `__NEXT_DATA__` permanece como fallback.
PAGE_DATA_JS = """
const next = document.getElementById('__NEXT_DATA__');
return {
  nextData: (next && next.textContent) || '',
  initialData: window.__INITIAL_DATA__ || null,
  hydrationData: window.__staticRouterHydrationData || null,
};
"""
NEXT_DATA_JS = "return document.getElementById('__NEXT_DATA__')?.textContent || ''"
BODY_JSON_JS = "return document.body.innerText || document.body.textContent || ''"

CLOUDFLARE_MARKERS = (
    "just a moment",
    "cf-browser-verification",
    "cf-chl-",
    "checking your browser",
    "attention required!",
    "cf-error",
    "performing security verification",
    "security service to protect",
)

CHORD_LINE_RE = re.compile(
    r"^\s*\d+\s*;[^;\n]+\s*;\s*-?\d+(?:\.\d+)?\s*;\s*-?\d+(?:\.\d+)?",
    re.MULTILINE,
)

CF_CHALLENGE_TIMEOUT = float(os.getenv("CHORDIFY_CHALLENGE_TIMEOUT", "18") or 18)
CF_CHALLENGE_POLL = 2.0
PAGE_LOAD_TIMEOUT = float(os.getenv("CHORDIFY_PAGE_LOAD_TIMEOUT", "30") or 30)
API_TIMEOUT = float(os.getenv("CHORDIFY_API_TIMEOUT", str(CF_CHALLENGE_TIMEOUT)) or CF_CHALLENGE_TIMEOUT)
HTTP_TIMEOUT = float(os.getenv("CHORDIFY_HTTP_TIMEOUT", "15") or 15)

_SUFFIX_MAP = {
    "maj": "",
    "min": "m",
    "min7": "m7",
    "maj7": "7",
    "sus4": "sus4",
    "sus2": "sus2",
    "dim": "dim",
    "aug": "aug",
    "7": "7",
    "m7": "m7",
    "maj6": "6",
    "min6": "m6",
    "6": "6",
    "9": "9",
    "add9": "add9",
    "m9": "m9",
    "maj9": "maj9",
    "min9": "m9",
    "dim7": "dim7",
    "m7b5": "m7b5",
    "sus": "sus",
    "": "",
}

_SOLFEGE_TO_LETTER = {
    "Do": "C",
    "Re": "D",
    "Mi": "E",
    "Fa": "F",
    "Sol": "G",
    "So": "G",
    "La": "A",
    "Si": "B",
}

_UNICODE_TRANS = str.maketrans(
    {
        "♭": "b",
        "♯": "#",
        "𝄽": "N",
        "𝄻": "N",
        "⁰": "0",
        "¹": "1",
        "²": "2",
        "³": "3",
        "⁴": "4",
        "⁵": "5",
        "⁶": "6",
        "⁷": "7",
        "⁸": "8",
        "⁹": "9",
        "ₘ": "m",
        "ᵐ": "m",
        "ᵃ": "a",
        "ʲ": "j",
        "ᵘ": "u",
        "ˢ": "s",
        "ⁱ": "i",
        "⁻": "-",
    }
)


def _env_bool(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def chrome_profile_dir() -> Path:
    """Diretório do perfil dedicado do Chrome usado nas consultas ao Chordify."""
    configured = os.getenv("CHORDIFY_PROFILE_DIR")
    if configured:
        return Path(configured).expanduser()
    local_app_data = os.getenv("LOCALAPPDATA")
    base = Path(local_app_data) if local_app_data else Path.home() / ".local" / "share"
    return base / "live-setlists" / "chrome-profile"


def _profile_directory() -> str:
    return os.getenv("CHORDIFY_PROFILE_DIRECTORY", "Default") or "Default"


def _chrome_binary() -> str | None:
    candidates = [
        os.getenv("CHORDIFY_CHROME_BINARY"),
        os.getenv("CHROME_BINARY"),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        str(Path(os.getenv("LOCALAPPDATA", "")) / "Google" / "Chrome" / "Application" / "chrome.exe"),
        "/usr/bin/google-chrome",
        "/usr/bin/chromium",
        "/usr/bin/chromium-browser",
    ]
    for candidate in candidates:
        if candidate and Path(candidate).exists():
            return candidate
    return None


def open_chordify_login(url: str = "https://chordify.net/") -> Path:
    """Abre o Chrome no perfil dedicado para login manual único no Chordify.

    Depois de fazer login (e resolver o Cloudflare), feche essa janela antes de
    usar o botão "Buscar BPM, tom e cifras": o ChromeDriver não consegue abrir
    um perfil que já está em uso.
    """
    chrome = _chrome_binary()
    if not chrome:
        raise FileNotFoundError(
            "Google Chrome não encontrado. Instale o Chrome ou defina CHROME_BINARY."
        )
    profile = chrome_profile_dir()
    profile.mkdir(parents=True, exist_ok=True)
    subprocess.Popen(
        [
            chrome,
            f"--user-data-dir={profile}",
            f"--profile-directory={_profile_directory()}",
            "--no-first-run",
            "--no-default-browser-check",
            url,
        ]
    )
    logger.info("Perfil dedicado do Chordify aberto em %s", profile)
    return profile


def _normalize_chord_symbol(symbol: str) -> str:
    value = str(symbol or "").translate(_UNICODE_TRANS)
    value = re.sub(r"\s+", "", value)
    if not value:
        return ""
    if value == "N":
        return "N"
    parts = [part.strip("/") for part in value.split("/")]
    normalized = []
    for part in parts:
        root = part
        suffix = ""
        for prefix, letter in _SOLFEGE_TO_LETTER.items():
            if part.startswith(prefix):
                root = letter
                suffix = part[len(prefix) :]
                break
        normalized.append(root + suffix)
    return "/".join(part for part in normalized if part)


def format_note(note: str) -> str:
    note = _normalize_chord_symbol(note)
    if note == "N":
        return note
    for wrong, right in NOTE_MAP.items():
        note = note.replace(wrong, right)
    if not note:
        return ""
    base = note.split(":")[0]
    suffix = note.split(":")[1] if ":" in note else ""
    for prefix, replacement in _SUFFIX_MAP.items():
        if suffix.startswith(prefix):
            return base + replacement + suffix[len(prefix) :]
    return base + suffix


def youtube_id_from_filename(file_name: str) -> str | None:
    match = YOUTUBE_ID_PATTERN.search(file_name)
    return match.group(1) if match else None


def parse_chords(chords: str) -> list[dict[str, Any]]:
    result = []
    for line in chords.strip().splitlines():
        parts = line.split(";")
        if len(parts) < 4:
            continue
        note = _normalize_chord_symbol(parts[1])
        if not note or note == "N":
            continue
        try:
            start = float(parts[2])
            end = float(parts[3])
        except ValueError:
            continue
        result.append(
            {
                "note": note,
                "note_fmt": format_note(note),
                "start": start,
                "end": end,
                "tempo": int(parts[0]) if parts[0].isdigit() else None,
            }
        )
    return result


def _coerce_bpm(value: Any) -> Any:
    if value in (None, ""):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        match = re.search(r"\d+(?:\.\d+)?", str(value))
        if not match:
            return None
        number = float(match.group())
    return int(number) if number == int(number) else round(number, 2)


def normalize_response(data: dict[str, Any]) -> dict[str, Any]:
    raw_chords = data.get("chords")
    if isinstance(raw_chords, str):
        chords = parse_chords(raw_chords)
    else:
        chords = data.get("chords_lyrics") or []
    chords = chords if isinstance(chords, list) else []

    info = data.get("chordInfo") if isinstance(data.get("chordInfo"), dict) else {}
    bpm = _coerce_bpm(
        data.get("derivedBpm")
        or info.get("derivedBpm")
        or data.get("bpm")
        or data.get("tempo")
    )
    raw_key = (
        data.get("derivedKey")
        or info.get("derivedKey")
        or data.get("key")
        or data.get("format_key")
        or ""
    )
    musical_key = format_note(str(raw_key)) if raw_key else ""
    if not musical_key and chords:
        musical_key = chords[0].get("note_fmt") or ""

    return {
        "bpm": bpm,
        "musical_key": musical_key,
        "chords": chords,
        "source": data.get("source", ""),
        "raw": data,
    }


def _safe_json_loads(text: str) -> Any | None:
    body = str(text or "").strip()
    if not body or body[0] not in "{[":
        return None
    lower = body.lower()
    if any(marker in lower for marker in CLOUDFLARE_MARKERS):
        return None
    try:
        return json.loads(body)
    except (json.JSONDecodeError, ValueError):
        return None


def _looks_like_blocked_page(source: str) -> bool:
    lower = str(source or "").lower()
    return any(marker in lower for marker in CLOUDFLARE_MARKERS)


def _iter_nested(value: Any):
    yield value
    if isinstance(value, dict):
        for item in value.values():
            yield from _iter_nested(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _iter_nested(item)


def _find_chords_payload(value: Any) -> tuple[str, dict[str, Any]] | None:
    fallback: tuple[str, dict[str, Any]] | None = None
    for item in _iter_nested(value):
        if not isinstance(item, dict):
            continue
        chords = item.get("chords")
        if not isinstance(chords, str) or not CHORD_LINE_RE.search(chords):
            continue
        info = item.get("chordInfo")
        if isinstance(info, dict) and ("derivedBpm" in info or "derivedKey" in info):
            return chords, info
        if fallback is None:
            fallback = (chords, info if isinstance(info, dict) else {})
    return fallback


def _extract_from_page_data(data: Any) -> dict[str, Any] | None:
    if not isinstance(data, dict):
        return None
    for root in (data.get("hydrationData"), data.get("initialData")):
        found = _find_chords_payload(root)
        if found:
            chords, info = found
            payload: dict[str, Any] = {
                "chords": chords,
                "chordInfo": info,
                "source": "page_hydration",
            }
            if info.get("derivedBpm") is not None:
                payload["derivedBpm"] = info["derivedBpm"]
            if info.get("derivedKey"):
                payload["derivedKey"] = info["derivedKey"]
            return payload
    return None


def _extract_from_payload(payload: Any) -> dict[str, Any] | None:
    found = _find_chords_payload(payload)
    if found:
        chords, info = found
        result: dict[str, Any] = {
            "chords": chords,
            "chordInfo": info,
            "source": "page_next_data",
        }
        if info.get("derivedBpm") is not None:
            result["derivedBpm"] = info["derivedBpm"]
        if info.get("derivedKey"):
            result["derivedKey"] = info["derivedKey"]
        return result

    if not isinstance(payload, dict):
        return None
    found_data: dict[str, Any] = {}
    stack = [payload]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            for key in ("chords", "derivedKey", "derivedBpm", "youtube_id"):
                if key not in found_data and isinstance(node.get(key), (str, int, float)):
                    found_data[key] = node[key]
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    if "chords" not in found_data:
        return None
    found_data["chords"] = str(found_data.get("chords") or "")
    found_data["source"] = "page_next_data"
    return found_data


def _extract_chords_from_dom(driver: Any) -> dict[str, Any] | None:
    try:
        from selenium.webdriver.common.by import By

        nodes = driver.find_elements(By.CSS_SELECTOR, "[data-chord], .chord")
        lines = []
        for node in nodes:
            note = _normalize_chord_symbol(node.get_attribute("data-chord") or node.text or "")
            if note and note != "N":
                lines.append(f"0;{note};0;0")
        if not lines:
            return None
        return {"chords": "\n".join(lines), "source": "selenium_dom"}
    except Exception as exc:
        logger.debug("Falha ao extrair acordes do DOM: %s", exc)
        return None


def fetch_with_requests(youtube_id: str) -> dict[str, Any]:
    response = requests.get(
        CHORDIFY_URL.format(quote(youtube_id, safe="")),
        headers=DEFAULT_HEADERS,
        timeout=HTTP_TIMEOUT,
    )
    response.raise_for_status()
    payload = _safe_json_loads(response.text)
    if not isinstance(payload, dict) or not payload.get("chords"):
        raise ValueError("resposta HTTP do Chordify sem acordes")
    payload.setdefault("youtube_id", youtube_id)
    payload["source"] = "requests"
    return normalize_response(payload)


def _driver_service():
    driver_path = os.getenv("CHROMEDRIVER_PATH")
    if driver_path and Path(driver_path).exists():
        from selenium.webdriver.chrome.service import Service

        return Service(executable_path=driver_path)
    return None


def _build_options():
    from selenium.webdriver.chrome.options import Options

    options = Options()
    chrome = _chrome_binary()
    if chrome:
        options.binary_location = chrome

    profile = chrome_profile_dir()
    profile.mkdir(parents=True, exist_ok=True)
    options.add_argument(f"--user-data-dir={profile}")
    options.add_argument(f"--profile-directory={_profile_directory()}")

    if _env_bool("CHORDIFY_HEADLESS", False):
        options.add_argument("--headless=new")
    else:
        options.add_argument("--start-minimized")
        options.add_argument("--window-size=1280,900")

    options.add_argument("--no-first-run")
    options.add_argument("--no-default-browser-check")
    options.add_argument("--disable-blink-features=AutomationControlled")
    options.add_experimental_option("excludeSwitches", ["enable-automation"])
    options.add_experimental_option("useAutomationExtension", False)
    return options


def _apply_stealth(driver: Any) -> None:
    try:
        driver.execute_cdp_cmd(
            "Page.addScriptToEvaluateOnNewDocument",
            {
                "source": (
                    "Object.defineProperty(navigator, 'webdriver', "
                    "{get: () => undefined});"
                )
            },
        )
    except Exception:
        logger.debug("navigator.webdriver não pôde ser mascarado.")


def _create_driver():
    from selenium import webdriver

    options = _build_options()
    service = _driver_service()
    if service is not None:
        driver = webdriver.Chrome(service=service, options=options)
    else:
        driver = webdriver.Chrome(options=options)
    _apply_stealth(driver)
    return driver


def _safe_get(driver: Any, url: str, label: str) -> None:
    try:
        driver.get(url)
    except Exception as exc:
        logger.warning("Chordify[%s] driver.get(%s) retornou %s; seguindo com o DOM atual.", label, url, exc)


def _wait_for_json_body(driver: Any, timeout: float = API_TIMEOUT) -> str:
    deadline = time.monotonic() + timeout
    last_text = ""
    while time.monotonic() < deadline:
        try:
            title = str(getattr(driver, "title", "") or "")
        except Exception:
            title = ""
        try:
            text = str(driver.execute_script(BODY_JSON_JS) or "").strip()
        except Exception:
            text = ""
        if text:
            last_text = text
            payload = _safe_json_loads(text)
            if isinstance(payload, dict) and payload.get("chords"):
                return text
            blocked = _looks_like_blocked_page(text[:1000]) or _looks_like_blocked_page(title)
            if not blocked and text[:1] in "{[":
                return text
        time.sleep(CF_CHALLENGE_POLL)
    return last_text


def _wait_next_data(driver: Any, timeout: float = CF_CHALLENGE_TIMEOUT) -> str:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            value = driver.execute_script(NEXT_DATA_JS) or ""
        except Exception:
            value = ""
        if value.strip():
            return value
        try:
            from selenium.webdriver.common.by import By

            if driver.find_elements(By.CSS_SELECTOR, "[data-chord], .chord"):
                return ""
        except Exception:
            pass
        time.sleep(CF_CHALLENGE_POLL)
    return ""


def _read_page_data(driver: Any) -> Any:
    try:
        return driver.execute_script(PAGE_DATA_JS)
    except Exception as exc:
        logger.debug("Chordify[page] falha ao ler dados da página: %s", exc)
        return None


def fetch_with_selenium(youtube_id: str) -> dict[str, Any]:
    driver = _create_driver()
    try:
        try:
            driver.set_page_load_timeout(PAGE_LOAD_TIMEOUT)
            driver.set_script_timeout(10)
        except Exception as exc:
            logger.debug("Não foi possível ajustar timeouts do Chrome: %s", exc)

        api_url = CHORDIFY_URL.format(quote(youtube_id, safe=""))
        _safe_get(driver, api_url, "api")
        api_text = _wait_for_json_body(driver)
        if not _looks_like_blocked_page(api_text[:500]):
            payload = _safe_json_loads(api_text)
            if isinstance(payload, dict) and payload.get("chords"):
                payload.setdefault("youtube_id", youtube_id)
                payload["source"] = "selenium_api"
                return normalize_response(payload)

        page_url = CHORDIFY_PAGE_URL.format(quote(youtube_id, safe=""))
        _safe_get(driver, page_url, "pagina")
        page_data = _extract_from_page_data(_read_page_data(driver))
        if page_data:
            page_data.setdefault("youtube_id", youtube_id)
            return normalize_response(page_data)

        next_data = _wait_next_data(driver)
        raw_data = _safe_json_loads(next_data) if next_data else None
        if raw_data is not None:
            extracted = _extract_from_payload(raw_data)
            if extracted:
                extracted.setdefault("youtube_id", youtube_id)
                return normalize_response(extracted)

        dom_data = _extract_chords_from_dom(driver)
        if dom_data:
            dom_data.setdefault("youtube_id", youtube_id)
            return normalize_response(dom_data)

        if _looks_like_blocked_page(str(getattr(driver, "page_source", "") or "")):
            raise RuntimeError(
                "página protegida por verificação do Cloudflare. "
                "Abra 'Abrir login do Chordify', faça login e feche a janela."
            )
        raise RuntimeError(f"nenhum acorde encontrado na página para {youtube_id}")
    finally:
        try:
            driver.quit()
        except Exception:
            pass


def fetch_chordify(youtube_id: str) -> dict[str, Any]:
    if not _env_bool("CHORDIFY_SKIP_HTTP", False):
        try:
            return fetch_with_requests(youtube_id)
        except (requests.RequestException, ValueError) as request_error:
            logger.info("HTTP Chordify falhou para %s: %s; tentando Selenium", youtube_id, request_error)

    try:
        result = fetch_with_selenium(youtube_id)
    except Exception as exc:
        raise RuntimeError(
            "Não foi possível consultar o Chordify. Abra 'Abrir login do Chordify', "
            "faça login, feche a janela do Chrome e tente novamente. "
            f"Detalhe: {exc}"
        ) from exc

    logger.info(
        "Chordify ok para %s via %s (bpm=%s tom=%s acordes=%d)",
        youtube_id,
        result.get("source") or "desconhecido",
        result.get("bpm"),
        result.get("musical_key"),
        len(result.get("chords") or []),
    )
    return result
