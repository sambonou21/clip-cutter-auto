"""FFmpeg export pipeline for Clip Cutter Auto.

Turns a source video + selected ranges into ready-to-post clips:
vertical / square / landscape framing, center crop or blurred background,
H.264 + AAC MP4 with faststart, optional burned-in subtitles and title banner.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import threading
from dataclasses import dataclass

import analyzer
import subtitles

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0

FORMAT_SIZES: dict[str, tuple[int, int] | None] = {
    "9:16": (1080, 1920),
    "1:1": (1080, 1080),
    "4:5": (1080, 1350),
    "16:9": (1920, 1080),
    "original": None,
}

PRESETS: dict[str, tuple[str, int]] = {
    "fast": ("veryfast", 23),
    "balanced": ("medium", 21),
    "high": ("slow", 18),
}

SUBTITLE_STYLE_VERTICAL = (
    "FontName=Segoe UI,FontSize=17,Bold=1,PrimaryColour=&H00FFFFFF,"
    "OutlineColour=&H00120A0C,BackColour=&H90000000,BorderStyle=1,"
    "Outline=2.6,Shadow=0,Alignment=2,MarginV=20,MarginL=30,MarginR=30"
)
SUBTITLE_STYLE_WIDE = (
    "FontName=Segoe UI,FontSize=15,Bold=1,PrimaryColour=&H00FFFFFF,"
    "OutlineColour=&H00120A0C,BackColour=&H90000000,BorderStyle=1,"
    "Outline=2.4,Shadow=0,Alignment=2,MarginV=10,MarginL=30,MarginR=30"
)


@dataclass
class ExportOptions:
    source_path: str = ""
    fmt: str = "9:16"
    framing: str = "crop"
    quality: str = "balanced"
    subs_mode: str = "none"
    sub_file: str = ""
    whisper_model: str = "small"
    overlay_title: str = ""
    output_dir: str = ""
    source_width: int = 1920
    source_height: int = 1080


def safe_name(name: str, limit: int = 70) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", name or "").strip(" .")
    cleaned = re.sub(r"\s+", " ", cleaned)
    if len(cleaned) > limit:
        cleaned = cleaned[:limit].rstrip(" .")
    return cleaned or "clip"


def clock_tag(seconds: float) -> str:
    sec = int(max(0, round(seconds)))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}h{m:02d}m{s:02d}s" if h else f"{m:02d}m{s:02d}s"


def unique_path(path: str) -> str:
    if not os.path.exists(path):
        return path
    base, ext = os.path.splitext(path)
    n = 2
    while os.path.exists(f"{base}_{n}{ext}"):
        n += 1
    return f"{base}_{n}{ext}"


def _font_file() -> str | None:
    windir = os.environ.get("WINDIR", r"C:\Windows")
    for name in ("segoeuib.ttf", "arialbd.ttf", "segoeui.ttf"):
        path = os.path.join(windir, "Fonts", name)
        if os.path.isfile(path):
            return path
    return None


def _ffmpeg_path_expr(path: str) -> str:
    return path.replace("\\", "/").replace(":", r"\:")


def _drawtext_filter(text: str, fontsize: int, font: str) -> str:
    clean = (text or "").replace("\r", " ").replace("\n", " ").replace("'", "\u2019").strip()
    if not clean:
        return ""
    return (
        f"drawtext=fontfile='{_ffmpeg_path_expr(font)}':text='{clean}':expansion=none:"
        f"fontsize={fontsize}:fontcolor=white:box=1:boxcolor=0xd6284a@0.88:boxborderw={max(10, fontsize // 3)}:"
        f"x=(w-text_w)/2:y=h*0.065"
    )


def build_filters(width: int | None, height: int | None, framing: str,
                  subs_name: str | None, title: str, source_width: int, source_height: int):
    """Return (filter_complex or None, vf or None, extra map args)."""
    fmt_width = width or source_width or 1920
    fmt_height = height or source_height or 1080
    vertical = fmt_height > fmt_width
    style = SUBTITLE_STYLE_VERTICAL if vertical else SUBTITLE_STYLE_WIDE
    tail: list[str] = []
    if subs_name:
        tail.append(f"subtitles={subs_name}:force_style='{style}'")
    font = _font_file()
    if title and title.strip() and font:
        fontsize = max(28, int(min(fmt_width, fmt_height) * 0.058))
        draw = _drawtext_filter(title, fontsize, font)
        if draw:
            tail.append(draw)

    if framing == "blur" and width and height:
        chain = ",".join(["setsar=1"] + tail)
        graph = (
            f"[0:v]split=2[bg][fg];"
            f"[bg]scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},gblur=sigma=28[bgb];"
            f"[fg]scale={width}:{height}:force_original_aspect_ratio=decrease[fgs];"
            f"[bgb][fgs]overlay=(W-w)/2:(H-h)/2,{chain}[v]"
        )
        return graph, None, ["-map", "[v]"]
    if framing == "crop" and width and height:
        base = f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},setsar=1"
        vf = ",".join([base] + tail)
    else:
        vf = ",".join(tail) if tail else "null"
    return None, vf, ["-map", "0:v:0"]


def export_clip(source: str, start: float, end: float, index: int, options: ExportOptions,
                cancel_event: threading.Event | None = None, on_progress=None) -> str:
    """Export one clip; returns the final path. Raises RuntimeError with ffmpeg's message on failure."""
    ff = analyzer.ffmpeg_path()
    if not ff:
        raise RuntimeError("ffmpeg introuvable.")
    if not os.path.isfile(source):
        raise RuntimeError("Vidéo source introuvable.")
    if end <= start:
        raise RuntimeError("Bornes du clip invalides.")
    os.makedirs(options.output_dir, exist_ok=True)
    size = FORMAT_SIZES.get(options.fmt, FORMAT_SIZES["9:16"])
    width, height = (size if size else (None, None))
    preset, crf = PRESETS.get(options.quality, PRESETS["balanced"])
    duration = end - start

    work_dir = tempfile.mkdtemp(prefix="cca-export-")
    try:
        subs_name = None
        if options.subs_mode != "none":
            srt = subtitles.make_clip_srt(
                source, start, end, options.subs_mode, options.sub_file,
                options.whisper_model, work_dir=work_dir,
            )
            if srt and os.path.isfile(srt):
                subs_name = os.path.basename(srt)
        graph, vf, map_args = build_filters(
            width, height, options.framing, subs_name, options.overlay_title,
            options.source_width, options.source_height,
        )
        base = safe_name(os.path.splitext(os.path.basename(source))[0])
        out_path = unique_path(os.path.join(
            options.output_dir, f"{base}_clip{index:02d}_{clock_tag(start)}.mp4"
        ))
        cmd = [
            ff, "-hide_banner", "-loglevel", "error", "-y",
            "-ss", f"{max(0.0, start):.3f}", "-i", source,
            "-t", f"{max(0.1, duration):.3f}",
        ]
        if graph:
            cmd += ["-filter_complex", graph]
        else:
            cmd += ["-vf", vf]
        cmd += map_args + ["-map", "0:a:0?"]
        cmd += [
            "-c:v", "libx264", "-preset", preset, "-crf", str(crf), "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart",
            "-progress", "pipe:1", "-nostats", out_path,
        ]
        if on_progress:
            on_progress(1.0, "Préparation…")
        proc = subprocess.Popen(
            cmd, cwd=work_dir, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace", creationflags=CREATE_NO_WINDOW,
        )
        cancelled = False
        if proc.stdout:
            for line in proc.stdout:
                if cancel_event is not None and cancel_event.is_set():
                    cancelled = True
                    proc.kill()
                    break
                line = line.strip()
                if line.startswith("out_time_us=") or line.startswith("out_time_ms="):
                    try:
                        seconds = int(line.split("=", 1)[1]) / 1_000_000.0
                    except ValueError:
                        continue
                    pct = max(1.0, min(99.0, 100.0 * seconds / max(0.1, duration)))
                    if on_progress:
                        on_progress(pct, f"Export clip {index:02d}… {pct:.0f} %")
        stderr_text = ""
        try:
            stderr_text = proc.stderr.read() if proc.stderr else ""
        except Exception:
            stderr_text = ""
        try:
            if proc.stdout:
                proc.stdout.close()
            if proc.stderr:
                proc.stderr.close()
        except Exception:
            pass
        try:
            code = proc.wait(timeout=10)
        except Exception:
            proc.kill()
            code = -9
        if cancelled:
            try:
                if os.path.isfile(out_path):
                    os.remove(out_path)
            except OSError:
                pass
            raise InterruptedError("Export annulé.")
        if code != 0 or not os.path.isfile(out_path) or os.path.getsize(out_path) < 1024:
            tail = (stderr_text or "").strip().splitlines()[-3:]
            raise RuntimeError("ffmpeg a échoué : " + (" | ".join(tail) if tail else f"code {code}"))
        if on_progress:
            on_progress(100.0, "Terminé")
        return out_path
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
