"""Subtitle helpers for Clip Cutter Auto: SRT/VTT parsing, slicing, Whisper (optional)."""
from __future__ import annotations

import importlib.util
import os
import re
import tempfile
from dataclasses import dataclass


@dataclass
class Cue:
    start: float
    end: float
    text: str


_TIME_RE = re.compile(
    r"(?:(\d+):)?(\d{1,2}):(\d{1,2})[.,](\d{1,3})"
)


def _to_seconds(match: re.Match) -> float:
    hours = int(match.group(1) or 0)
    minutes = int(match.group(2))
    seconds = int(match.group(3))
    frac = match.group(4)
    frac_val = int(frac) / (10 ** len(frac))
    return hours * 3600 + minutes * 60 + seconds + frac_val


def parse_cues(path: str) -> list[Cue]:
    """Parse an .srt or .vtt file into sorted cues."""
    with open(path, "r", encoding="utf-8-sig", errors="replace") as fh:
        raw = fh.read()
    lines = raw.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    cues: list[Cue] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if "-->" in line:
            left, right = line.split("-->", 1)
            m1 = _TIME_RE.search(left)
            m2 = _TIME_RE.search(right)
            if m1 and m2:
                start = _to_seconds(m1)
                end = _to_seconds(m2)
                i += 1
                text_lines: list[str] = []
                while i < len(lines) and lines[i].strip() != "":
                    if "-->" in lines[i]:
                        break
                    text_lines.append(re.sub(r"<[^>]+>", "", lines[i]).strip())
                    i += 1
                text = "\n".join(t for t in text_lines if t)
                if text and end > start:
                    cues.append(Cue(start=start, end=end, text=text))
                continue
        i += 1
    cues.sort(key=lambda c: c.start)
    return cues


def slice_cues(cues: list[Cue], clip_start: float, clip_end: float) -> list[Cue]:
    """Return cues relative to the clip start, clipped to [0, clip_end - clip_start]."""
    length = max(0.0, clip_end - clip_start)
    out: list[Cue] = []
    for cue in cues:
        if cue.end <= clip_start or cue.start >= clip_end:
            continue
        start = max(0.0, cue.start - clip_start)
        end = min(length, cue.end - clip_start)
        if end - start < 0.08:
            continue
        out.append(Cue(start=start, end=end, text=cue.text))
    return out


def _srt_time(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    ms_total = int(round(seconds * 1000))
    ms = ms_total % 1000
    total_s = ms_total // 1000
    s = total_s % 60
    m = (total_s // 60) % 60
    h = total_s // 3600
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def write_srt(cues: list[Cue], path: str) -> str:
    chunks: list[str] = []
    for index, cue in enumerate(cues, start=1):
        chunks.append(f"{index}\n{_srt_time(cue.start)} --> {_srt_time(cue.end)}\n{cue.text}\n")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(chunks))
    return path


def whisper_available() -> bool:
    try:
        return importlib.util.find_spec("faster_whisper") is not None
    except (ImportError, ValueError):
        return False


def whisper_version() -> str:
    try:
        import faster_whisper  # type: ignore
        return getattr(faster_whisper, "__version__", "installé")
    except Exception:
        return ""


def transcribe_with_whisper(media_path: str, model_size: str = "small") -> list[Cue]:
    """Transcribe a media file with faster-whisper (local, CPU). Raises RuntimeError if absent."""
    if not whisper_available():
        raise RuntimeError(
            "Whisper local indisponible : installez faster-whisper (pip install faster-whisper) "
            "ou importez un fichier .srt / .vtt."
        )
    from faster_whisper import WhisperModel  # type: ignore

    model = WhisperModel(model_size, device="cpu", compute_type="int8")
    segments, _info = model.transcribe(media_path, vad_filter=True, beam_size=1)
    cues: list[Cue] = []
    for seg in segments:
        text = (seg.text or "").strip()
        if text:
            cues.append(Cue(start=float(seg.start), end=float(seg.end), text=text))
    return cues


def make_clip_srt(media_path: str, clip_start: float, clip_end: float,
                  subs_mode: str, sub_file: str = "", whisper_model: str = "small",
                  work_dir: str | None = None) -> str | None:
    """Build a temp .srt for one clip; returns path or None when no subtitles apply."""
    if subs_mode == "none":
        return None
    target_dir = work_dir or tempfile.mkdtemp(prefix="cca-subs-")
    os.makedirs(target_dir, exist_ok=True)
    srt_path = os.path.join(target_dir, "subs.srt")
    if subs_mode == "file":
        if not sub_file or not os.path.isfile(sub_file):
            raise RuntimeError("Fichier de sous-titres introuvable.")
        cues = slice_cues(parse_cues(sub_file), clip_start, clip_end)
        if not cues:
            return None
        return write_srt(cues, srt_path)
    if subs_mode == "whisper":
        import subprocess
        import analyzer

        ff = analyzer.ffmpeg_path()
        if not ff:
            raise RuntimeError("ffmpeg introuvable pour l'extraction audio Whisper.")
        wav = os.path.join(target_dir, "audio.wav")
        cmd = [
            ff, "-hide_banner", "-loglevel", "error", "-y",
            "-ss", f"{max(0.0, clip_start):.3f}", "-i", media_path,
            "-t", f"{max(0.1, clip_end - clip_start):.3f}",
            "-vn", "-ac", "1", "-ar", "16000", wav,
        ]
        subprocess.run(cmd, check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        cues = transcribe_with_whisper(wav, whisper_model)
        if not cues:
            return None
        return write_srt(cues, srt_path)
    return None
