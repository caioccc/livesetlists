from __future__ import annotations

import json
import logging
import os
import re
import time
from typing import Any
from urllib.parse import quote

import requests

logger = logging.getLogger("live-setlists.chordify")

CHORDIFY_URL = "https://chordify.net/api/v2/songs/youtube:{}/chords?vocabulary=extended_inversions"
YOUTUBE_ID_PATTERN = re.compile(r"\[([A-Za-z0-9_-]{6,20})\]")
NOTE_MAP = {"Ds": "Eb", "Gs": "Ab", "As": "Bb"}
DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/137.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json,text/plain,*/*",
}


def youtube_id_from_filename(file_name: str) -> str | None:
    match = YOUTUBE_ID_PATTERN.search(file_name)
    return match.group(1) if match else None


def format_note(note: str) -> str:
    for wrong, right in NOTE_MAP.items():
        note = note.replace(wrong, right)
    if note == "N":
        return note
    base, _, suffix = note.partition(":")
    suffix_map = {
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
        "9": "9",
        "add9": "add9",
        "m9": "m9",
        "maj9": "maj9",
        "dim7": "dim7",
        "m7b5": "m7b5",
        "sus": "sus",
        "": "",
    }
    for prefix, replacement in suffix_map.items():
        if suffix.startswith(prefix):
            return base + replacement + suffix[len(prefix) :]
    return base + suffix


def parse_chords(chords: str) -> list[dict[str, Any]]:
    result = []
    for line in chords.strip().splitlines():
        parts = line.split(";")
        if len(parts) < 4 or parts[1] == "N":
            continue
        try:
            start = float(parts[2])
            end = float(parts[3])
        except ValueError:
            continue
        result.append(
            {
                "note": parts[1],
                "note_fmt": format_note(parts[1]),
                "start": start,
                "end": end,
                "tempo": int(parts[0]) if parts[0].isdigit() else None,
            }
        )
    return result


def normalize_response(data: dict[str, Any]) -> dict[str, Any]:
    raw_chords = data.get("chords")
    chords = parse_chords(raw_chords) if isinstance(raw_chords, str) else data.get("chords_lyrics", [])
    return {
        "bpm": data.get("bpm") or data.get("tempo"),
        "musical_key": format_note(str(data.get("derivedKey", ""))),
        "chords": chords if isinstance(chords, list) else [],
        "raw": data,
    }


def fetch_with_requests(youtube_id: str) -> dict[str, Any]:
    response = requests.get(
        CHORDIFY_URL.format(quote(youtube_id, safe="")),
        headers=DEFAULT_HEADERS,
        timeout=30,
    )
    response.raise_for_status()
    return normalize_response(response.json())


def fetch_with_selenium(youtube_id: str) -> dict[str, Any]:
    from selenium import webdriver
    from selenium.webdriver.chrome.options import Options

    options = Options()
    options.add_argument("--headless=new")
    options.add_argument("--disable-gpu")
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")
    options.add_argument("--window-size=1920,1080")
    options.add_argument(f"--user-agent={DEFAULT_HEADERS['User-Agent']}")
    if os.getenv("CHROME_BINARY"):
        options.binary_location = os.environ["CHROME_BINARY"]
    driver = webdriver.Chrome(options=options)
    try:
        driver.get(CHORDIFY_URL.format(quote(youtube_id, safe="")))
        time.sleep(2)
        return normalize_response(json.loads(driver.find_element("tag name", "body").text))
    finally:
        driver.quit()


def fetch_chordify(youtube_id: str) -> dict[str, Any]:
    try:
        return fetch_with_requests(youtube_id)
    except (requests.RequestException, ValueError) as request_error:
        logger.warning("HTTP Chordify falhou para %s: %s; tentando Selenium", youtube_id, request_error)
        return fetch_with_selenium(youtube_id)
