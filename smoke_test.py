"""Offscreen smoke test: builds the window, checks pages, clips table and themes."""
from __future__ import annotations

import os
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["APPDATA"] = tempfile.mkdtemp(prefix="cca-smoke-")

from PySide6.QtWidgets import QApplication

import analyzer
import config
import main


def run() -> int:
    app = QApplication(sys.argv)
    window = main.MainWindow()
    window.show()
    for _ in range(4):
        app.processEvents()
    assert window.stack.count() == 4, window.stack.count()

    # Inject a couple of clips as if analysis had found them.
    window.clips = [
        main.ClipItem(id=1, start=12.0, end=42.0, score=81.5, reason="Audio + scènes"),
        main.ClipItem(id=2, start=61.5, end=91.5, score=74.0, reason="Changement de scène"),
    ]
    window._rebuild_clips_table()
    window._update_stats()
    assert window.clips_table.rowCount() == 2
    assert "2" in window.stats_label.text()

    window.apply_theme("dark")
    assert window.current_theme == "dark"
    window.apply_theme("light")
    assert window.current_theme == "light"
    for page in (1, 2, 3, 0):
        window.switch_page(page)
        app.processEvents()
    assert window.stack.currentIndex() == 0

    # Persistence round-trip.
    window.settings["theme"] = "dark"
    window.settings["count"] = 7
    config.save(window.settings)
    loaded = config.load()
    assert loaded["theme"] == "dark" and loaded["count"] == 7

    assert analyzer.ffmpeg_path(), "ffmpeg introuvable"
    window.close()
    print(f"smoke ok, pages: {window.stack.count()} | clips: 2 | theme: {window.current_theme} | ffmpeg ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
