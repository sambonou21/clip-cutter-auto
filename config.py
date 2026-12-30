"""Persistent settings + export history for Clip Cutter Auto."""
from __future__ import annotations

import json
import os
from typing import Any

APP_NAME = "ClipCutterAuto"
HISTORY_LIMIT = 500

MODES = ("auto", "audio", "scenes", "regular")
FORMATS = ("9:16", "1:1", "4:5", "16:9", "original")
FRAMINGS = ("crop", "blur", "original")
SENSITIVITIES = ("prudent", "equilibre", "intense")
QUALITIES = ("fast", "balanced", "high")
SUBS_MODES = ("none", "file", "whisper")
WHISPER_MODELS = ("tiny", "base", "small", "medium")


def config_dir() -> str:
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    path = os.path.join(base, APP_NAME)
    os.makedirs(path, exist_ok=True)
    return path


def config_path() -> str:
    return os.path.join(config_dir(), "config.json")


def default_output_dir() -> str:
    downloads = os.path.join(os.path.expanduser("~"), "Downloads")
    if not os.path.isdir(downloads):
        downloads = os.path.expanduser("~")
    return os.path.join(downloads, "ClipCutterAuto")


def defaults() -> dict[str, Any]:
    return {
        "theme": "light",
        "output_dir": default_output_dir(),
        "mode": "auto",
        "count": 5,
        "duration": 30,
        "format": "9:16",
        "framing": "crop",
        "sensitivity": "equilibre",
        "subs_mode": "none",
        "sub_file": "",
        "overlay_title": "",
        "quality": "balanced",
        "whisper_model": "small",
        "history": [],
    }


def load() -> dict[str, Any]:
    data = defaults()
    try:
        with open(config_path(), "r", encoding="utf-8") as fh:
            raw = json.load(fh)
        if isinstance(raw, dict):
            for key in data:
                if key in raw:
                    data[key] = raw[key]
    except (OSError, ValueError):
        pass
    if data.get("theme") not in ("light", "dark"):
        data["theme"] = "light"
    if data.get("mode") not in MODES:
        data["mode"] = "auto"
    if data.get("format") not in FORMATS:
        data["format"] = "9:16"
    if data.get("framing") not in FRAMINGS:
        data["framing"] = "crop"
    if data.get("sensitivity") not in SENSITIVITIES:
        data["sensitivity"] = "equilibre"
    if data.get("quality") not in QUALITIES:
        data["quality"] = "balanced"
    if data.get("subs_mode") not in SUBS_MODES:
        data["subs_mode"] = "none"
    if data.get("whisper_model") not in WHISPER_MODELS:
        data["whisper_model"] = "small"
    try:
        data["count"] = max(1, min(20, int(data.get("count", 5))))
    except (TypeError, ValueError):
        data["count"] = 5
    try:
        data["duration"] = max(5, min(180, int(data.get("duration", 30))))
    except (TypeError, ValueError):
        data["duration"] = 30
    if not isinstance(data.get("history"), list):
        data["history"] = []
    for key in ("output_dir", "sub_file", "overlay_title"):
        if not isinstance(data.get(key), str):
            data[key] = defaults()[key]
    return data


def save(data: dict[str, Any]) -> None:
    history = data.get("history", [])
    if isinstance(history, list) and len(history) > HISTORY_LIMIT:
        data["history"] = history[-HISTORY_LIMIT:]
    tmp = config_path() + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, config_path())
    except OSError:
        pass
