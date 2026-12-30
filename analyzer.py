"""Video probing + automatic highlight detection for Clip Cutter Auto.

No third-party Python dependency: audio loudness is read as raw PCM from ffmpeg,
scene cuts come from ffmpeg's scene score on keyframes, then both scores are
fused into non-overlapping clip candidates.
"""
from __future__ import annotations

import array
import bisect
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from collections import deque
from dataclasses import dataclass

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
AUDIO_HOP = 0.5
# 8 kHz mono keeps speech + music envelope accurate; decode speed is I/O bound anyway.
AUDIO_RATE = 8000


@dataclass
class MediaInfo:
    path: str
    title: str
    duration: float
    width: int
    height: int
    fps: float
    has_audio: bool
    size_bytes: int


@dataclass
class Highlight:
    start: float
    end: float
    score: float
    reason: str


@dataclass
class AnalysisResult:
    info: MediaInfo
    highlights: list[Highlight]
    energy_curve: list[float]
    scene_times: list[float]


def ffmpeg_path() -> str | None:
    for var in ("CCA_FFMPEG", "FLUXGRAB_FFMPEG"):
        env = os.environ.get(var)
        if env and os.path.isfile(env):
            return env
    candidates: list[str] = []
    if getattr(sys, "frozen", False):
        base = getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
        exe_dir = os.path.dirname(sys.executable)
        candidates += [
            os.path.join(base, "ffmpeg", "ffmpeg.exe"),
            os.path.join(base, "_internal", "ffmpeg", "ffmpeg.exe"),
            os.path.join(exe_dir, "_internal", "ffmpeg", "ffmpeg.exe"),
            os.path.join(exe_dir, "ffmpeg", "ffmpeg.exe"),
        ]
    here = os.path.dirname(os.path.abspath(__file__))
    candidates += [
        os.path.join(here, "ffmpeg", "ffmpeg.exe"),
        os.path.join(here, "_internal", "ffmpeg", "ffmpeg.exe"),
    ]
    which = shutil.which("ffmpeg")
    if which:
        candidates.append(which)
    for candidate in candidates:
        if candidate and os.path.isfile(candidate):
            return candidate
    try:
        import imageio_ffmpeg  # type: ignore
        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and os.path.isfile(exe):
            return exe
    except Exception:
        pass
    return None


def probe(path: str) -> MediaInfo:
    """Read duration, resolution, fps and audio presence from ffmpeg's banner."""
    ff = ffmpeg_path()
    if not ff:
        raise RuntimeError("ffmpeg introuvable.")
    if not os.path.isfile(path):
        raise RuntimeError("Fichier vidéo introuvable.")
    proc = subprocess.run(
        [ff, "-hide_banner", "-i", path],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        encoding="utf-8", errors="replace", creationflags=CREATE_NO_WINDOW,
    )
    banner = proc.stderr or ""
    if "No such file" in banner or "Invalid data" in banner:
        raise RuntimeError("Fichier vidéo illisible ou format non reconnu.")
    duration = 0.0
    match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", banner)
    if match:
        duration = int(match.group(1)) * 3600 + int(match.group(2)) * 60 + float(match.group(3))
    width = height = 0
    fps = 0.0
    has_audio = False
    for line in banner.splitlines():
        stripped = line.strip()
        if stripped.startswith("Stream ") and "Video:" in stripped:
            res = re.search(r"(\d{2,5})x(\d{2,5})", stripped)
            if res and not width:
                width, height = int(res.group(1)), int(res.group(2))
            rate = re.search(r"(\d+(?:\.\d+)?)\s*fps", stripped)
            if rate and not fps:
                try:
                    fps = float(rate.group(1))
                except ValueError:
                    fps = 0.0
        elif stripped.startswith("Stream ") and "Audio:" in stripped:
            has_audio = True
    if duration <= 0:
        raise RuntimeError("Durée de la vidéo introuvable.")
    title = os.path.splitext(os.path.basename(path))[0]
    return MediaInfo(
        path=path, title=title, duration=duration, width=width, height=height,
        fps=fps, has_audio=has_audio, size_bytes=os.path.getsize(path) if os.path.isfile(path) else 0,
    )


def _norm_curve(values: list[float]) -> list[float]:
    if not values:
        return []
    ordered = sorted(values)
    n = len(ordered)
    p10 = ordered[int(n * 0.10)]
    p95 = ordered[min(n - 1, int(n * 0.95))]
    span = p95 - p10
    if span <= 1e-9:
        span = max(ordered[-1], 1e-9)
        p10 = 0.0
    return [max(0.0, min(1.0, (v - p10) / span)) * 100.0 for v in values]


def analyze_audio(path: str, duration: float, cancel_event: threading.Event | None = None,
                  on_progress=None) -> tuple[list[float], float]:
    """Return (normalized energy curve per 0.5 s window, raw values)."""
    ff = ffmpeg_path()
    if not ff or duration <= 0:
        return [], AUDIO_HOP
    cmd = [
        ff, "-hide_banner", "-loglevel", "error", "-i", path,
        "-vn", "-ac", "1", "-ar", str(AUDIO_RATE), "-f", "s16le", "-",
    ]
    try:
        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=CREATE_NO_WINDOW, bufsize=max(4096, AUDIO_RATE * 2),
        )
    except OSError:
        return [], AUDIO_HOP
    raw: list[float] = []
    total_windows = max(1, int(math.ceil(duration / AUDIO_HOP)))
    samples_per_window = int(AUDIO_RATE * AUDIO_HOP)
    bytes_per_window = samples_per_window * 2
    try:
        while True:
            if cancel_event is not None and cancel_event.is_set():
                proc.kill()
                break
            chunk = proc.stdout.read(bytes_per_window) if proc.stdout else b""
            if not chunk:
                break
            if len(chunk) % 2:
                chunk = chunk[:-1]
            if not chunk:
                break
            samples = array.array("h")
            samples.frombytes(chunk)
            if sys.byteorder == "big":
                samples.byteswap()
            count = len(samples)
            if count:
                total = 0
                for value in samples:
                    total += value * value
                raw.append(math.sqrt(total / count))
            else:
                raw.append(0.0)
            if on_progress and (len(raw) % 4 == 0):
                pct = min(40.0, 40.0 * len(raw) / total_windows)
                on_progress(pct, "Analyse de l'énergie audio…")
    finally:
        try:
            if proc.stdout:
                proc.stdout.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=3)
        except Exception:
            proc.kill()
    return _norm_curve(raw), AUDIO_HOP


def analyze_scenes(path: str, duration: float, threshold: float = 0.30,
                   cancel_event: threading.Event | None = None,
                   on_progress=None) -> list[float]:
    """Detect scene cuts using ffmpeg's scene score on keyframes (fast)."""
    ff = ffmpeg_path()
    if not ff or duration <= 0:
        return []
    tmp_dir = tempfile.mkdtemp(prefix="cca-scene-")
    meta_name = "scenes.txt"
    meta_path = os.path.join(tmp_dir, meta_name)
    # Relative metadata path + cwd avoids ffmpeg filter option escaping issues with "C:".
    vf = f"scale=160:-2,select='gt(scene,{threshold:.2f})',metadata=print:file={meta_name}"
    cmd = [
        ff, "-hide_banner", "-nostats", "-loglevel", "error", "-skip_frame", "nokey",
        "-i", path, "-an", "-sn", "-dn", "-vf", vf, "-f", "null", "-",
        "-progress", "pipe:2",
    ]
    try:
        proc = subprocess.Popen(
            cmd, cwd=tmp_dir, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace", creationflags=CREATE_NO_WINDOW,
        )
    except OSError:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        return []
    try:
        last_pct = 0.0
        if proc.stderr:
            for line in proc.stderr:
                if cancel_event is not None and cancel_event.is_set():
                    proc.kill()
                    break
                line = line.strip()
                if line.startswith("out_time_us=") or line.startswith("out_time_ms="):
                    try:
                        value = int(line.split("=", 1)[1]) / 1_000_000.0
                    except ValueError:
                        continue
                    pct = 40.0 + 45.0 * min(1.0, max(0.0, value / max(0.1, duration)))
                    if on_progress and pct - last_pct >= 1.0:
                        last_pct = pct
                        on_progress(pct, "Détection des changements de scène…")
    finally:
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
    times: list[float] = []
    try:
        with open(meta_path, "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                match = re.search(r"pts_time:([0-9]+(?:\.[0-9]+)?)", line)
                if match:
                    value = float(match.group(1))
                    if 0.0 < value < duration:
                        times.append(value)
    except OSError:
        pass
    shutil.rmtree(tmp_dir, ignore_errors=True)
    times.sort()
    return times


def _sliding_max(values: list[float], window: int) -> list[float]:
    if not values or window <= 0:
        return []
    if window > len(values):
        window = len(values)
    out: list[float] = []
    dq: deque[int] = deque()
    for i, value in enumerate(values):
        while dq and values[dq[-1]] <= value:
            dq.pop()
        dq.append(i)
        if dq[0] <= i - window:
            dq.popleft()
        if i >= window - 1:
            out.append(values[dq[0]])
    return out


def _window_scores(energy: list[float], scene_times: list[float], duration: float,
                   target: float, hop: float, mode: str) -> list[tuple[float, float]]:
    """Return [(start_seconds, score_0_100)] for every possible window start."""
    step = 0.5
    win = max(1, int(round(target / hop)))
    prefix = [0.0]
    for value in energy:
        prefix.append(prefix[-1] + value)
    total_windows = int(max(1.0, duration - target) / step) + 1
    starts: list[float] = []
    scores: list[float] = []

    # Audio component: mean energy + peak energy inside the window.
    window_count = len(energy) - win + 1
    maxes = _sliding_max(energy, win) if window_count > 0 and energy else []
    scene_sorted = sorted(scene_times)
    scene_density_norm = max(1.0, target / 3.0)

    for k in range(total_windows):
        start = k * step
        idx = int(round(start / hop))
        audio_score = 0.0
        if energy and idx + win <= len(energy) and idx < len(maxes):
            mean_val = (prefix[idx + win] - prefix[idx]) / win
            peak_val = maxes[idx]
            audio_score = 0.55 * mean_val + 0.45 * peak_val
        elif energy and idx < len(energy):
            end_idx = min(len(energy), idx + win)
            mean_val = (prefix[end_idx] - prefix[idx]) / max(1, end_idx - idx)
            audio_score = mean_val * 0.6
        scene_score = 0.0
        if scene_sorted and mode in ("auto", "scenes"):
            lo = bisect.bisect_left(scene_sorted, start)
            hi = bisect.bisect_right(scene_sorted, start + target)
            scene_score = min(1.0, (hi - lo) / scene_density_norm) * 100.0
        if mode == "audio":
            score = audio_score
        elif mode == "scenes":
            score = 0.85 * scene_score + 0.15 * audio_score
        elif mode == "regular":
            score = 100.0
        else:
            score = 0.70 * audio_score + 0.30 * scene_score
        starts.append(start)
        scores.append(score)
    return list(zip(starts, scores))


def detect_highlights(info: MediaInfo, energy: list[float], hop: float,
                      scene_times: list[float], count: int, target: float,
                      mode: str = "auto", sensitivity: str = "equilibre") -> list[Highlight]:
    duration = info.duration
    count = max(1, min(20, int(count)))
    target = max(3.0, min(float(target), duration))
    if mode == "regular":
        if count <= 1:
            starts = [max(0.0, (duration - target) / 2.0)]
        elif count * target >= duration:
            starts = [i * (duration - target) / (count - 1) for i in range(count)]
        else:
            starts = [i * (duration - target) / (count - 1) for i in range(count)]
        step = (duration - target) / max(1, count - 1) if count > 1 else 0.0
        starts = sorted(set(round(s, 2) for s in starts))
        return [
            Highlight(start=s, end=min(duration, s + target), score=75.0,
                      reason="Découpage régulier")
            for s in starts
        ]

    reason_map = {
        "audio": "Pic d'énergie audio",
        "scenes": "Changement de scène",
        "auto": "Audio + scènes",
    }
    gap = {"prudent": 2.0, "equilibre": 1.0, "intense": 0.4}.get(sensitivity, 1.0)
    if not energy and not scene_times:
        # Nothing to analyze: evenly spread fallback clips.
        return detect_highlights(info, [], hop, [], count, target, "regular", sensitivity)
    windows = _window_scores(energy, scene_times, duration, target, hop, mode)
    ranked = sorted(windows, key=lambda item: item[1], reverse=True)
    # Prefer the middle of flat high-score plateaus and snap to scene cuts when possible.
    chosen: list[tuple[float, float]] = []
    for start, score in ranked:
        if len(chosen) >= count:
            break
        end = start + target
        if any(not (end + gap <= c_start or start >= c_end + gap) for c_start, c_end in chosen):
            continue
        chosen.append((start, end))
    if not chosen:
        chosen = [(0.0, min(duration, target))]
    chosen.sort()

    highlights: list[Highlight] = []
    for start, end in chosen:
        snapped_start = start
        if scene_times and mode in ("auto", "scenes"):
            lo = bisect.bisect_left(scene_times, start - 1.5)
            hi = bisect.bisect_right(scene_times, start + 1.5)
            nearest = None
            best_delta = 99.0
            for index in range(lo, hi):
                delta = abs(scene_times[index] - start)
                if delta < best_delta:
                    best_delta = delta
                    nearest = scene_times[index]
            if nearest is not None:
                candidate_start = max(0.0, min(duration - target, nearest))
                if candidate_start >= 0.0 and candidate_start + target <= duration + 0.01:
                    snapped_start = candidate_start
        snapped_start = round(max(0.0, min(duration - target, snapped_start)), 2)
        snapped_end = round(min(duration, snapped_start + target), 2)
        # Recover the score of the chosen window.
        best_score = 0.0
        for w_start, w_score in windows:
            if abs(w_start - start) < 0.26:
                best_score = w_score
                break
        reason = reason_map.get(mode, "Auto") if best_score > 0.05 else "Complément (zone calme)"
        highlights.append(Highlight(
            start=snapped_start, end=snapped_end,
            score=round(min(100.0, best_score), 1),
            reason=reason,
        ))
    highlights.sort(key=lambda h: h.start)
    return highlights


def analyze(path: str, count: int = 5, target: float = 30.0, mode: str = "auto",
            sensitivity: str = "equilibre",
            cancel_event: threading.Event | None = None,
            on_progress=None) -> AnalysisResult:
    """Full pipeline: probe -> audio energy -> scene cuts -> highlight selection."""
    def report(pct: float, text: str) -> None:
        if on_progress:
            on_progress(pct, text)

    report(1.0, "Lecture des informations vidéo…")
    info = probe(path)
    if cancel_event is not None and cancel_event.is_set():
        return AnalysisResult(info, [], [], [])
    energy: list[float] = []
    hop = AUDIO_HOP
    if info.has_audio and mode in ("auto", "audio", "scenes"):
        report(3.0, "Analyse de l'énergie audio…")
        energy, hop = analyze_audio(
            path, info.duration,
            cancel_event=cancel_event,
            on_progress=lambda p, t: report(min(40.0, p), t),
        )
    if cancel_event is not None and cancel_event.is_set():
        return AnalysisResult(info, [], energy, [])
    scene_times: list[float] = []
    if mode in ("auto", "scenes"):
        threshold = {"prudent": 0.40, "equilibre": 0.30, "intense": 0.22}.get(sensitivity, 0.30)
        report(42.0, "Détection des changements de scène…")
        scene_times = analyze_scenes(
            path, info.duration, threshold=threshold,
            cancel_event=cancel_event,
            on_progress=lambda p, t: report(min(88.0, p), t),
        )
    if cancel_event is not None and cancel_event.is_set():
        return AnalysisResult(info, [], energy, scene_times)
    report(92.0, "Sélection des moments forts…")
    highlights = detect_highlights(info, energy, hop, scene_times, count, target, mode, sensitivity)
    report(100.0, "Analyse terminée.")
    return AnalysisResult(info, highlights, energy, scene_times)
