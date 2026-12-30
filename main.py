#!/usr/bin/env python3
"""Clip Cutter Auto — détecte les moments forts et exporte des clips courts.

Windows x64 · PySide6 + ffmpeg embarqué.
Pages : Découper, Clips, Historique, Paramètres.
Toutes les fonctions sont incluses (sans licence) ; tout est calculé en local.
"""
from __future__ import annotations

import os
import re
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from string import Template

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QButtonGroup, QCheckBox, QComboBox, QFileDialog,
    QFrame, QGridLayout, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit,
    QMainWindow, QMessageBox, QProgressBar, QPushButton, QRadioButton, QSpinBox,
    QStackedWidget, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

import analyzer
import clipper
import config
import subtitles

APP_VERSION = "1.0.0"
APP_TITLE = "Clip Cutter Auto — Découpe auto Shorts / TikTok / Reels"
VIDEO_EXTS = {".mp4", ".mkv", ".mov", ".avi", ".webm", ".m4v", ".ts", ".flv", ".wmv", ".mpg", ".mpeg"}


def resource_path(*parts: str) -> str:
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, *parts)


def fmt_clock(seconds: float) -> str:
    sec = max(0, int(round(seconds or 0)))
    if sec < 3600:
        return f"{sec // 60:02d}:{sec % 60:02d}"
    return f"{sec // 3600}:{(sec % 3600) // 60:02d}:{sec % 60:02d}"


def parse_timecode(text: str) -> float | None:
    raw = (text or "").strip().replace(",", ".")
    if not raw:
        return None
    parts = raw.split(":")
    try:
        if len(parts) == 1:
            value = float(parts[0])
        elif len(parts) == 2:
            value = int(parts[0]) * 60 + float(parts[1])
        elif len(parts) == 3:
            value = int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
        else:
            return None
    except ValueError:
        return None
    return value if value >= 0 else None


def human_duration(seconds: float) -> str:
    sec = max(0, int(round(seconds or 0)))
    if sec < 60:
        return f"{sec} s"
    if sec < 3600:
        return f"{sec // 60} min {sec % 60:02d} s"
    return f"{sec // 3600} h {(sec % 3600) // 60:02d} min"


def human_size(num: float) -> str:
    n = float(num or 0)
    for unit in ("o", "Ko", "Mo", "Go"):
        if n < 1024 or unit == "Go":
            return f"{int(n)} o" if unit == "o" else f"{n:.1f} {unit}"
        n /= 1024.0
    return f"{n:.1f} Go"


@dataclass
class ClipItem:
    id: int
    start: float
    end: float
    score: float
    reason: str
    selected: bool = True
    state: str = "ready"  # ready | running | done | cancelled | error
    percent: float = 0.0
    filepath: str = ""
    error: str = ""


# --------------------------------------------------------------------------
# Workers
# --------------------------------------------------------------------------

class AnalyzeWorker(QThread):
    progress = Signal(float, str)
    done = Signal(object)
    failed = Signal(str)
    cancelled = Signal()

    def __init__(self, path: str, count: int, target: float, mode: str,
                 sensitivity: str, cancel_event: threading.Event, parent=None):
        super().__init__(parent)
        self.path = path
        self.count = count
        self.target = target
        self.mode = mode
        self.sensitivity = sensitivity
        self.cancel_event = cancel_event

    def run(self) -> None:
        try:
            result = analyzer.analyze(
                self.path, count=self.count, target=self.target, mode=self.mode,
                sensitivity=self.sensitivity, cancel_event=self.cancel_event,
                on_progress=lambda pct, text: self.progress.emit(float(pct), str(text)),
            )
            if self.cancel_event.is_set():
                self.cancelled.emit()
            else:
                self.done.emit(result)
        except Exception as exc:
            self.failed.emit(f"{type(exc).__name__}: {exc}")


class ExportWorker(QThread):
    clipProgress = Signal(int, float, str)
    clipFinished = Signal(int, str, str)
    allFinished = Signal()

    def __init__(self, jobs: list[tuple[int, int, float, float]], options: clipper.ExportOptions,
                 cancel_event: threading.Event, parent=None):
        super().__init__(parent)
        self.jobs = jobs
        self.options = options
        self.cancel_event = cancel_event

    def run(self) -> None:
        for clip_id, index, start, end in self.jobs:
            if self.cancel_event.is_set():
                self.clipFinished.emit(clip_id, "cancelled", "")
                continue
            try:
                def cb(pct, text, _id=clip_id):
                    self.clipProgress.emit(_id, float(pct), str(text))
                path = clipper.export_clip(
                    self.options.source_path, start, end, index, self.options,
                    cancel_event=self.cancel_event, on_progress=cb,
                )
                self.clipFinished.emit(clip_id, "done", path)
            except InterruptedError:
                self.clipFinished.emit(clip_id, "cancelled", "")
            except Exception as exc:
                self.clipFinished.emit(clip_id, "error", str(exc))
        self.allFinished.emit()


# --------------------------------------------------------------------------
# Main window
# --------------------------------------------------------------------------

class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP_TITLE)
        self.resize(1360, 880)
        self.setMinimumSize(1120, 720)
        self.setAcceptDrops(True)
        icon = resource_path("assets", "icon.ico")
        if os.path.isfile(icon):
            self.setWindowIcon(QIcon(icon))

        self.settings = config.load()
        self.source_path: str = ""
        self.media_info: analyzer.MediaInfo | None = None
        self.clips: list[ClipItem] = []
        self.next_clip_id = 1
        self.analyze_worker: AnalyzeWorker | None = None
        self.export_worker: ExportWorker | None = None
        self.analyze_cancel = threading.Event()
        self.export_cancel = threading.Event()
        self._building_clips = False
        self.ffmpeg = analyzer.ffmpeg_path()
        self.current_theme = self.settings.get("theme", "light")
        self.history_entries: list[dict] = list(self.settings.get("history", []))

        central = QWidget()
        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self._build_sidebar())

        content = QWidget()
        content.setObjectName("content")
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(26, 22, 26, 18)
        content_layout.setSpacing(14)
        self.stack = QStackedWidget()
        self.page_cut = self._build_cut_page()
        self.page_clips = self._build_clips_page()
        self.page_history = self._build_history_page()
        self.page_settings = self._build_settings_page()
        for page in (self.page_cut, self.page_clips, self.page_history, self.page_settings):
            self.stack.addWidget(page)
        content_layout.addWidget(self.stack, 1)
        content_layout.addWidget(self._build_footer())
        root.addWidget(content, 1)
        self.setCentralWidget(central)

        self.nav_buttons[0].setChecked(True)
        self.apply_theme(self.current_theme)
        self._refresh_history_table()
        self._rebuild_clips_table()
        self._update_stats()

    # ---- sidebar ----
    def _build_sidebar(self) -> QFrame:
        sidebar = QFrame()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(232)
        side = QVBoxLayout(sidebar)
        side.setContentsMargins(18, 22, 18, 18)
        side.setSpacing(6)

        logo = QLabel("CLIP\nCUTTER")
        logo.setObjectName("logo")
        side.addWidget(logo)
        tag = QLabel("Découpe auto Shorts / TikTok")
        tag.setObjectName("tagline")
        side.addWidget(tag)
        side.addSpacing(16)

        self.nav_group = QButtonGroup(self)
        self.nav_group.setExclusive(True)
        self.nav_buttons: list[QPushButton] = []
        for index, label in enumerate(("Découper", "Clips", "Historique", "Paramètres")):
            btn = QPushButton(label)
            btn.setCheckable(True)
            btn.setObjectName("navBtn")
            btn.setCursor(Qt.PointingHandCursor)
            btn.clicked.connect(lambda _=False, i=index: self.switch_page(i))
            self.nav_group.addButton(btn, index)
            self.nav_buttons.append(btn)
            side.addWidget(btn)
        side.addStretch(1)

        stats_box = QFrame()
        stats_box.setObjectName("statsBox")
        stats_layout = QVBoxLayout(stats_box)
        stats_layout.setContentsMargins(12, 10, 12, 10)
        stats_layout.setSpacing(4)
        cap = QLabel("CLIPS")
        cap.setObjectName("statsCaption")
        stats_layout.addWidget(cap)
        self.stats_label = QLabel("0 détecté · 0 exporté")
        self.stats_label.setObjectName("statsValue")
        self.stats_label.setWordWrap(True)
        stats_layout.addWidget(self.stats_label)
        side.addWidget(stats_box)

        self.theme_btn = QPushButton("Passer en sombre")
        self.theme_btn.setObjectName("ghost")
        self.theme_btn.setCursor(Qt.PointingHandCursor)
        self.theme_btn.clicked.connect(self._toggle_theme)
        side.addWidget(self.theme_btn)

        open_dir = QPushButton("Ouvrir le dossier")
        open_dir.setObjectName("ghost")
        open_dir.setCursor(Qt.PointingHandCursor)
        open_dir.clicked.connect(self._open_output_dir)
        side.addWidget(open_dir)
        return sidebar

    # ---- cut page ----
    def _build_cut_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        head = QVBoxLayout()
        title = QLabel("Découper")
        title.setObjectName("pageTitle")
        sub = QLabel("Déposez une vidéo longue : Clip Cutter Auto repère les moments forts et prépare des clips prêts à publier.")
        sub.setObjectName("pageSub")
        head.addWidget(title)
        head.addWidget(sub)
        layout.addLayout(head)

        # Source card
        source_card = QFrame()
        source_card.setObjectName("card")
        sc = QVBoxLayout(source_card)
        sc.setContentsMargins(18, 16, 18, 16)
        sc.setSpacing(9)
        src_title = QLabel("Vidéo source")
        src_title.setObjectName("cardTitle")
        sc.addWidget(src_title)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.path_edit = QLineEdit()
        self.path_edit.setObjectName("pathEdit")
        self.path_edit.setPlaceholderText("Glissez une vidéo ici ou cliquez sur Parcourir…")
        self.path_edit.returnPressed.connect(self._on_path_entered)
        self.browse_btn = QPushButton("Parcourir…")
        self.browse_btn.setCursor(Qt.PointingHandCursor)
        self.browse_btn.clicked.connect(self._browse_source)
        self.analyze_btn = QPushButton("Analyser")
        self.analyze_btn.setObjectName("primary")
        self.analyze_btn.setCursor(Qt.PointingHandCursor)
        self.analyze_btn.clicked.connect(self.start_analysis)
        row.addWidget(self.path_edit, 1)
        row.addWidget(self.browse_btn)
        row.addWidget(self.analyze_btn)
        sc.addLayout(row)
        self.info_label = QLabel("Aucune vidéo chargée. Formats acceptés : MP4, MKV, MOV, AVI, WebM, M4V…")
        self.info_label.setObjectName("cardDetail")
        sc.addWidget(self.info_label)
        layout.addWidget(source_card)

        # Options card
        options_card = QFrame()
        options_card.setObjectName("card")
        oc = QVBoxLayout(options_card)
        oc.setContentsMargins(18, 16, 18, 16)
        oc.setSpacing(12)
        opt_title = QLabel("Réglages de détection")
        opt_title.setObjectName("cardTitle")
        oc.addWidget(opt_title)
        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(10)

        def field_label(text: str) -> QLabel:
            lbl = QLabel(text)
            lbl.setObjectName("fieldLabel")
            return lbl

        self.mode_combo = QComboBox()
        for label, key in (
            ("Auto — audio + scènes", "auto"),
            ("Énergie audio", "audio"),
            ("Changements de scène", "scenes"),
            ("Découpage régulier", "regular"),
        ):
            self.mode_combo.addItem(label, key)

        self.count_spin = QSpinBox()
        self.count_spin.setRange(1, 20)
        self.duration_spin = QSpinBox()
        self.duration_spin.setRange(5, 180)
        self.duration_spin.setSuffix(" s")

        self.format_combo = QComboBox()
        for label, key in (
            ("9:16 — 1080×1920 (Shorts / TikTok / Reels)", "9:16"),
            ("1:1 — 1080×1080 (Post carré)", "1:1"),
            ("4:5 — 1080×1350 (Feed)", "4:5"),
            ("16:9 — 1920×1080 (YouTube)", "16:9"),
            ("Original — sans redimensionner", "original"),
        ):
            self.format_combo.addItem(label, key)

        self.framing_combo = QComboBox()
        for label, key in (
            ("Rogner au centre", "crop"),
            ("Fond flou (arrière-plan flouté)", "blur"),
            ("Original (sans recadrage)", "original"),
        ):
            self.framing_combo.addItem(label, key)

        self.sensitivity_combo = QComboBox()
        for label, key in (("Prudente", "prudent"), ("Équilibrée", "equilibre"), ("Intense", "intense")):
            self.sensitivity_combo.addItem(label, key)

        grid.addWidget(field_label("Mode de détection"), 0, 0)
        grid.addWidget(self.mode_combo, 1, 0)
        grid.addWidget(field_label("Nombre de clips"), 0, 1)
        grid.addWidget(self.count_spin, 1, 1)
        grid.addWidget(field_label("Durée cible"), 0, 2)
        grid.addWidget(self.duration_spin, 1, 2)
        grid.setColumnStretch(0, 2)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(2, 1)

        grid.addWidget(field_label("Format d'export"), 2, 0)
        grid.addWidget(self.format_combo, 3, 0)
        grid.addWidget(field_label("Cadrage"), 2, 1)
        grid.addWidget(self.framing_combo, 3, 1)
        grid.addWidget(field_label("Sensibilité"), 2, 2)
        grid.addWidget(self.sensitivity_combo, 3, 2)
        oc.addLayout(grid)

        subs_row = QHBoxLayout()
        subs_row.setSpacing(10)
        subs_col = QVBoxLayout()
        subs_col.setSpacing(4)
        subs_col.addWidget(field_label("Sous-titres incrustés"))
        self.subs_combo = QComboBox()
        for label, key in (
            ("Aucun", "none"),
            ("Fichier SRT / VTT…", "file"),
            ("Whisper local (transcription auto)", "whisper"),
        ):
            self.subs_combo.addItem(label, key)
        subs_col.addWidget(self.subs_combo)
        subs_row.addLayout(subs_col, 1)

        self.subs_file_btn = QPushButton("Choisir le fichier…")
        self.subs_file_btn.setCursor(Qt.PointingHandCursor)
        self.subs_file_btn.clicked.connect(self._browse_sub_file)
        subs_row.addWidget(self.subs_file_btn, 0, Qt.AlignBottom)
        oc.addLayout(subs_row)
        self.sub_file_label = QLabel("Aucun fichier de sous-titres sélectionné.")
        self.sub_file_label.setObjectName("cardDetail")
        oc.addWidget(self.sub_file_label)

        title_col = QVBoxLayout()
        title_col.setSpacing(4)
        title_col.addWidget(field_label("Titre incrusté (optionnel)"))
        self.overlay_edit = QLineEdit()
        self.overlay_edit.setPlaceholderText("Ex. « INCROYABLE ! » — laissez vide pour aucun bandeau")
        title_col.addWidget(self.overlay_edit)
        oc.addLayout(title_col)

        self._load_options_into_ui()
        for combo in (self.mode_combo, self.format_combo, self.framing_combo, self.sensitivity_combo, self.subs_combo):
            combo.currentIndexChanged.connect(self._on_option_changed)
        for spin in (self.count_spin, self.duration_spin):
            spin.valueChanged.connect(self._on_option_changed)
        self.overlay_edit.editingFinished.connect(self._on_option_changed)
        layout.addWidget(options_card)

        # Progress + tip
        status_row = QHBoxLayout()
        status_row.setSpacing(12)
        self.analyze_bar = QProgressBar()
        self.analyze_bar.setRange(0, 100)
        self.analyze_bar.setValue(0)
        self.analyze_bar.setFixedHeight(8)
        self.analyze_bar.setTextVisible(False)
        self.analyze_bar.setMaximumWidth(320)
        self.analyze_status = QLabel("Prêt.")
        self.analyze_status.setObjectName("statusLine")
        status_row.addWidget(self.analyze_bar)
        status_row.addWidget(self.analyze_status, 1)
        layout.addLayout(status_row)

        tip = QLabel("Astuce : 9:16 + sous-titres incrustés = prêt pour Shorts, TikTok et Reels. "
                     "Découpage 100 % local, aucune vidéo envoyée en ligne.")
        tip.setObjectName("cardDetail")
        tip.setWordWrap(True)
        layout.addWidget(tip)
        layout.addStretch(1)
        return page

    def _load_options_into_ui(self) -> None:
        s = self.settings
        self._set_combo(self.mode_combo, s.get("mode", "auto"))
        self._set_combo(self.format_combo, s.get("format", "9:16"))
        self._set_combo(self.framing_combo, s.get("framing", "crop"))
        self._set_combo(self.sensitivity_combo, s.get("sensitivity", "equilibre"))
        self._set_combo(self.subs_combo, s.get("subs_mode", "none"))
        self.count_spin.setValue(int(s.get("count", 5)))
        self.duration_spin.setValue(int(s.get("duration", 30)))
        self.overlay_edit.setText(str(s.get("overlay_title", "")))
        self._refresh_sub_label()

    @staticmethod
    def _set_combo(combo: QComboBox, value) -> None:
        idx = combo.findData(value)
        if idx >= 0:
            combo.setCurrentIndex(idx)

    def _refresh_sub_label(self) -> None:
        mode = self.subs_combo.currentData()
        sub_file = self.settings.get("sub_file", "")
        if mode == "file":
            if sub_file:
                self.sub_file_label.setText("Fichier : " + sub_file)
            else:
                self.sub_file_label.setText("Choisissez un fichier .srt ou .vtt.")
        elif mode == "whisper":
            if subtitles.whisper_available():
                self.sub_file_label.setText("Whisper local détecté — transcription automatique de chaque clip.")
            else:
                self.sub_file_label.setText("Whisper local non installé : export possible avec un fichier .srt/.vtt à la place.")
        else:
            self.sub_file_label.setText("Aucun fichier de sous-titres sélectionné.")

    # ---- clips page ----
    def _build_clips_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        head = QVBoxLayout()
        title = QLabel("Clips")
        title.setObjectName("pageTitle")
        sub = QLabel("Cochez les moments à exporter. Double-cliquez sur Début ou Fin pour ajuster, ou ajoutez un clip manuel.")
        sub.setObjectName("pageSub")
        head.addWidget(title)
        head.addWidget(sub)
        layout.addLayout(head)

        card = QFrame()
        card.setObjectName("card")
        c = QVBoxLayout(card)
        c.setContentsMargins(18, 16, 18, 16)
        c.setSpacing(10)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.export_btn = QPushButton("Exporter la sélection")
        self.export_btn.setObjectName("primary")
        self.export_btn.setCursor(Qt.PointingHandCursor)
        self.export_btn.clicked.connect(self.start_export)
        self.select_all_btn = QPushButton("Tout sélectionner")
        self.select_all_btn.setCursor(Qt.PointingHandCursor)
        self.select_all_btn.clicked.connect(self._toggle_select_all)
        self.add_manual_btn = QPushButton("Clip manuel…")
        self.add_manual_btn.setCursor(Qt.PointingHandCursor)
        self.add_manual_btn.clicked.connect(self._add_manual_clip)
        self.remove_btn = QPushButton("Retirer")
        self.remove_btn.setObjectName("danger")
        self.remove_btn.setCursor(Qt.PointingHandCursor)
        self.remove_btn.clicked.connect(self._remove_selected_clips)
        self.cancel_export_btn = QPushButton("Annuler l'export")
        self.cancel_export_btn.setObjectName("danger")
        self.cancel_export_btn.setCursor(Qt.PointingHandCursor)
        self.cancel_export_btn.clicked.connect(self._cancel_export)
        self.cancel_export_btn.setVisible(False)
        open_btn = QPushButton("Ouvrir le dossier")
        open_btn.setCursor(Qt.PointingHandCursor)
        open_btn.clicked.connect(self._open_output_dir)
        for widget in (self.export_btn, self.select_all_btn, self.add_manual_btn,
                       self.remove_btn, self.cancel_export_btn):
            bar.addWidget(widget)
        bar.addStretch(1)
        bar.addWidget(open_btn)
        c.addLayout(bar)

        self.clips_status = QLabel("Aucun clip — analysez une vidéo dans l'onglet Découper.")
        self.clips_status.setObjectName("statusLine")
        c.addWidget(self.clips_status)

        self.clips_table = QTableWidget(0, 8)
        self.clips_table.setHorizontalHeaderLabels(
            ["#", "Début", "Fin", "Durée", "Score", "Motif", "État", "Fichier"]
        )
        self.clips_table.setAlternatingRowColors(True)
        self.clips_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.clips_table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.clips_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.clips_table.verticalHeader().setVisible(False)
        self.clips_table.verticalHeader().setDefaultSectionSize(38)
        header = self.clips_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        for col in (1, 2, 3, 4):
            header.setSectionResizeMode(col, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(5, QHeaderView.Interactive)
        header.setSectionResizeMode(6, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(7, QHeaderView.Stretch)
        self.clips_table.setColumnWidth(5, 170)
        self.clips_table.itemChanged.connect(self._on_clip_item_changed)
        self.clips_table.cellDoubleClicked.connect(self._on_clip_double_clicked)
        c.addWidget(self.clips_table, 1)

        prog_row = QHBoxLayout()
        prog_row.setSpacing(12)
        self.export_bar = QProgressBar()
        self.export_bar.setRange(0, 100)
        self.export_bar.setValue(0)
        self.export_bar.setFixedHeight(8)
        self.export_bar.setTextVisible(False)
        self.export_bar.setMaximumWidth(320)
        self.export_label = QLabel("En attente d'export.")
        self.export_label.setObjectName("statusLine")
        prog_row.addWidget(self.export_bar)
        prog_row.addWidget(self.export_label, 1)
        c.addLayout(prog_row)
        layout.addWidget(card, 1)
        return page

    # ---- history page ----
    def _build_history_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        head = QVBoxLayout()
        title = QLabel("Historique")
        title.setObjectName("pageTitle")
        sub = QLabel("Vos exports terminés, conservés localement.")
        sub.setObjectName("pageSub")
        head.addWidget(title)
        head.addWidget(sub)
        layout.addLayout(head)

        card = QFrame()
        card.setObjectName("card")
        c = QVBoxLayout(card)
        c.setContentsMargins(18, 16, 18, 16)
        c.setSpacing(10)
        self.history_table = QTableWidget(0, 5)
        self.history_table.setHorizontalHeaderLabels(["Date", "Titre", "Format", "Clips", "Dossier"])
        self.history_table.setAlternatingRowColors(True)
        self.history_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.history_table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.history_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.history_table.verticalHeader().setVisible(False)
        self.history_table.verticalHeader().setDefaultSectionSize(36)
        hh = self.history_table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.Stretch)
        hh.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(4, QHeaderView.Stretch)
        self.history_table.cellDoubleClicked.connect(lambda *_: self._open_history_folder())
        c.addWidget(self.history_table, 1)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        open_btn = QPushButton("Ouvrir le dossier")
        open_btn.setCursor(Qt.PointingHandCursor)
        open_btn.clicked.connect(self._open_history_folder)
        clear_btn = QPushButton("Effacer l'historique")
        clear_btn.setObjectName("danger")
        clear_btn.setCursor(Qt.PointingHandCursor)
        clear_btn.clicked.connect(self._clear_history)
        btn_row.addWidget(open_btn)
        btn_row.addWidget(clear_btn)
        btn_row.addStretch(1)
        c.addLayout(btn_row)
        layout.addWidget(card, 1)
        return page

    # ---- settings page ----
    def _build_settings_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        head = QVBoxLayout()
        title = QLabel("Paramètres")
        title.setObjectName("pageTitle")
        sub = QLabel("Apparence, dossier de sortie, qualité d'export et moteurs.")
        sub.setObjectName("pageSub")
        head.addWidget(title)
        head.addWidget(sub)
        layout.addLayout(head)

        # Appearance card
        look_card = QFrame()
        look_card.setObjectName("card")
        lc = QVBoxLayout(look_card)
        lc.setContentsMargins(18, 16, 18, 16)
        lc.setSpacing(8)
        look_title = QLabel("Apparence")
        look_title.setObjectName("cardTitle")
        lc.addWidget(look_title)
        theme_row = QHBoxLayout()
        theme_row.setSpacing(18)
        theme_lbl = QLabel("Thème :")
        theme_lbl.setObjectName("fieldLabel")
        self.radio_light = QRadioButton("Clair (vert clair, accents rouges)")
        self.radio_dark = QRadioButton("Sombre (vert profond, accents rouges)")
        self.radio_light.toggled.connect(self._on_theme_radio)
        theme_row.addWidget(theme_lbl)
        theme_row.addWidget(self.radio_light)
        theme_row.addWidget(self.radio_dark)
        theme_row.addStretch(1)
        lc.addLayout(theme_row)
        layout.addWidget(look_card)

        # Output & quality card
        out_card = QFrame()
        out_card.setObjectName("card")
        oc = QVBoxLayout(out_card)
        oc.setContentsMargins(18, 16, 18, 16)
        oc.setSpacing(10)
        out_title = QLabel("Dossiers & qualité")
        out_title.setObjectName("cardTitle")
        oc.addWidget(out_title)
        dir_row = QHBoxLayout()
        dir_row.setSpacing(8)
        dir_lbl = QLabel("Dossier de destination :")
        dir_lbl.setObjectName("fieldLabel")
        self.settings_dir_edit = QLineEdit(self.settings.get("output_dir", config.default_output_dir()))
        self.settings_dir_edit.setObjectName("pathEdit")
        browse_out = QPushButton("Parcourir…")
        browse_out.setCursor(Qt.PointingHandCursor)
        browse_out.clicked.connect(self._browse_settings_dir)
        dir_row.addWidget(dir_lbl)
        dir_row.addWidget(self.settings_dir_edit, 1)
        dir_row.addWidget(browse_out)
        oc.addLayout(dir_row)

        q_row = QHBoxLayout()
        q_row.setSpacing(12)
        q_lbl = QLabel("Qualité d'export :")
        q_lbl.setObjectName("fieldLabel")
        self.quality_combo = QComboBox()
        for label, key in (
            ("Rapide (très rapide, fichier plus léger)", "fast"),
            ("Équilibré (recommandé)", "balanced"),
            ("Haute qualité (plus lent)", "high"),
        ):
            self.quality_combo.addItem(label, key)
        self._set_combo(self.quality_combo, self.settings.get("quality", "balanced"))
        w_lbl = QLabel("Modèle Whisper :")
        w_lbl.setObjectName("fieldLabel")
        self.whisper_combo = QComboBox()
        for key in config.WHISPER_MODELS:
            self.whisper_combo.addItem(key, key)
        self._set_combo(self.whisper_combo, self.settings.get("whisper_model", "small"))
        q_row.addWidget(q_lbl)
        q_row.addWidget(self.quality_combo, 1)
        q_row.addSpacing(12)
        q_row.addWidget(w_lbl)
        q_row.addWidget(self.whisper_combo)
        oc.addLayout(q_row)

        save_row = QHBoxLayout()
        self.saved_label = QLabel("")
        self.saved_label.setObjectName("okLine")
        save_btn = QPushButton("Enregistrer les paramètres")
        save_btn.setObjectName("primary")
        save_btn.setCursor(Qt.PointingHandCursor)
        save_btn.clicked.connect(self._save_settings_page)
        save_row.addWidget(save_btn)
        save_row.addWidget(self.saved_label, 1)
        oc.addLayout(save_row)
        layout.addWidget(out_card)

        # Engine card
        engine_card = QFrame()
        engine_card.setObjectName("card")
        ec = QVBoxLayout(engine_card)
        ec.setContentsMargins(18, 16, 18, 16)
        ec.setSpacing(6)
        eng_title = QLabel("MOTEUR FFMPEG (analyse + export + sous-titres)")
        eng_title.setObjectName("engineCaption")
        ec.addWidget(eng_title)
        self.ffmpeg_line = QLabel("")
        self.ffmpeg_line.setObjectName("okLine" if self.ffmpeg else "warnLine")
        if self.ffmpeg:
            self.ffmpeg_line.setText("✓ Détecté : " + self.ffmpeg)
        else:
            self.ffmpeg_line.setText("✗ ffmpeg introuvable — relancez l'installation avec le Setup.")
        self.ffmpeg_line.setWordWrap(True)
        ec.addWidget(self.ffmpeg_line)
        wh_title = QLabel("WHISPER LOCAL (sous-titres automatiques)")
        wh_title.setObjectName("engineCaption")
        ec.addWidget(wh_title)
        if subtitles.whisper_available():
            wh_text = f"✓ faster-whisper installé ({subtitles.whisper_version() or 'ok'}) — transcription locale."
            wh_name = "okLine"
        else:
            wh_text = ("✗ faster-whisper absent — importez un .srt/.vtt, ou installez-le : "
                       "pip install faster-whisper")
            wh_name = "warnLine"
        wh_line = QLabel(wh_text)
        wh_line.setObjectName(wh_name)
        wh_line.setWordWrap(True)
        ec.addWidget(wh_line)
        ver = QLabel(f"Clip Cutter Auto {APP_VERSION} — Créé par Sam Web Business Services (SWBS)")
        ver.setObjectName("cardDetail")
        ec.addWidget(ver)
        layout.addWidget(engine_card)
        layout.addStretch(1)
        return page

    # ---- footer ----
    def _build_footer(self) -> QFrame:
        footer = QFrame()
        footer.setObjectName("footerBar")
        footer.setFixedHeight(44)
        row = QHBoxLayout(footer)
        row.setContentsMargins(14, 6, 14, 6)
        row.setSpacing(12)
        badge = QLabel("✓ SANS VIRUS")
        badge.setObjectName("shieldBadge")
        note = QLabel("Découpage 100 % local — aucune vidéo envoyée en ligne.")
        note.setObjectName("footerNote")
        credit = QLabel("Créé par Sam Web Business Services (SWBS)")
        credit.setObjectName("creditLabel")
        row.addWidget(badge)
        row.addWidget(note)
        row.addStretch(1)
        row.addWidget(credit)
        return footer

    # ------------------------------------------------------------------
    # Theme
    # ------------------------------------------------------------------
    def apply_theme(self, theme: str) -> None:
        self.current_theme = "dark" if theme == "dark" else "light"
        self.setStyleSheet(build_stylesheet(self.current_theme == "dark"))
        self.theme_btn.setText("Passer en clair" if self.current_theme == "dark" else "Passer en sombre")
        self.radio_dark.blockSignals(True)
        self.radio_light.blockSignals(True)
        self.radio_dark.setChecked(self.current_theme == "dark")
        self.radio_light.setChecked(self.current_theme == "light")
        self.radio_dark.blockSignals(False)
        self.radio_light.blockSignals(False)
        self._recolor_states()

    def _toggle_theme(self) -> None:
        self.settings["theme"] = "dark" if self.current_theme == "light" else "light"
        self.apply_theme(self.settings["theme"])
        config.save(self.settings)

    def _on_theme_radio(self) -> None:
        wanted = "dark" if self.radio_dark.isChecked() else "light"
        if wanted != self.current_theme:
            self.settings["theme"] = wanted
            self.apply_theme(wanted)
            config.save(self.settings)

    def _recolor_states(self) -> None:
        if not hasattr(self, "clips_table"):
            return
        dark = self.current_theme == "dark"
        colors = {
            "ready": "#ff7a92" if dark else "#b3182f",
            "running": "#ff9db0" if dark else "#c21f40",
            "done": "#7fe0a6" if dark else "#1d6b30",
            "cancelled": "#ffb84d" if dark else "#9a5b00",
            "error": "#ff9caa" if dark else "#b3182f",
        }
        state_text = {
            "ready": "Prêt", "running": "Export…", "done": "Terminé",
            "cancelled": "Annulé", "error": "Erreur",
        }
        self._building_clips = True
        try:
            for row, clip in enumerate(self.clips):
                item = self.clips_table.item(row, 6)
                if item is None:
                    continue
                item.setText(f"{state_text.get(clip.state, 'Prêt')} {clip.percent:.0f} %" if clip.state == "running" else state_text.get(clip.state, "Prêt"))
                from PySide6.QtGui import QColor
                item.setForeground(QColor(colors.get(clip.state, colors["ready"])))
                if clip.state == "error" and clip.error:
                    item.setToolTip(clip.error)
        finally:
            self._building_clips = False

    # ------------------------------------------------------------------
    # Options / settings persistence
    # ------------------------------------------------------------------
    def _on_option_changed(self, *_args) -> None:
        self._save_options()

    def _save_options(self) -> None:
        if not hasattr(self, "mode_combo"):
            return
        self.settings["mode"] = self.mode_combo.currentData()
        self.settings["format"] = self.format_combo.currentData()
        self.settings["framing"] = self.framing_combo.currentData()
        self.settings["sensitivity"] = self.sensitivity_combo.currentData()
        self.settings["subs_mode"] = self.subs_combo.currentData()
        self.settings["count"] = int(self.count_spin.value())
        self.settings["duration"] = int(self.duration_spin.value())
        self.settings["overlay_title"] = self.overlay_edit.text().strip()
        self._refresh_sub_label()
        config.save(self.settings)

    def _save_settings_page(self) -> None:
        self.settings["output_dir"] = self.settings_dir_edit.text().strip() or config.default_output_dir()
        self.settings["quality"] = self.quality_combo.currentData()
        self.settings["whisper_model"] = self.whisper_combo.currentData()
        config.save(self.settings)
        self.saved_label.setText("Paramètres enregistrés.")
        self._refresh_sub_label()

    # ------------------------------------------------------------------
    # Navigation
    # ------------------------------------------------------------------
    def switch_page(self, index: int) -> None:
        index = max(0, min(self.stack.count() - 1, index))
        self.stack.setCurrentIndex(index)
        for i, btn in enumerate(self.nav_buttons):
            btn.setChecked(i == index)

    # ------------------------------------------------------------------
    # Source selection & analysis
    # ------------------------------------------------------------------
    def _browse_source(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Choisir une vidéo", "", "Vidéos (*.mp4 *.mkv *.mov *.avi *.webm *.m4v *.ts *.flv *.wmv *.mpg *.mpeg);;Tous les fichiers (*.*)"
        )
        if path:
            self.set_source(path)

    def _on_path_entered(self) -> None:
        self.set_source(self.path_edit.text().strip())

    def set_source(self, path: str) -> bool:
        path = (path or "").strip().strip('"')
        if not path:
            return False
        ext = os.path.splitext(path)[1].lower()
        if not os.path.isfile(path):
            QMessageBox.warning(self, "Clip Cutter Auto", "Fichier introuvable :\n" + path)
            return False
        if ext not in VIDEO_EXTS:
            QMessageBox.warning(self, "Clip Cutter Auto",
                                "Format non reconnu. Utilisez MP4, MKV, MOV, AVI, WebM, M4V, TS, FLV, WMV, MPG.")
            return False
        self.source_path = os.path.abspath(path)
        self.path_edit.setText(self.source_path)
        self.media_info = None
        try:
            info = analyzer.probe(self.source_path)
            self.media_info = info
            audio = "audio ✓" if info.has_audio else "sans audio"
            fps = f" · {info.fps:.0f} fps" if info.fps else ""
            res = f"{info.width}×{info.height}" if info.width else "résolution inconnue"
            self.info_label.setText(
                f"{info.title} — {fmt_clock(info.duration)} · {res}{fps} · {audio} · {human_size(info.size_bytes)}"
            )
        except Exception as exc:
            self.info_label.setText("Lecture impossible : " + str(exc))
            return False
        if not self.analyze_btn.isEnabled():
            return True
        self.analyze_status.setText("Vidéo prête — cliquez sur Analyser.")
        self.analyze_bar.setValue(0)
        return True

    def _browse_sub_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Choisir un fichier de sous-titres", "",
            "Sous-titres (*.srt *.vtt *.ass *.ssa);;Tous les fichiers (*.*)",
        )
        if path:
            self.settings["sub_file"] = path
            self.settings["subs_mode"] = "file"
            self._set_combo(self.subs_combo, "file")
            config.save(self.settings)
            self._refresh_sub_label()

    def start_analysis(self) -> None:
        if self.analyze_worker is not None and self.analyze_worker.isRunning():
            return
        path = self.path_edit.text().strip() or self.source_path
        if not path:
            QMessageBox.information(self, "Clip Cutter Auto", "Choisissez d'abord une vidéo à découper.")
            return
        if not os.path.isfile(path):
            QMessageBox.warning(self, "Clip Cutter Auto", "Fichier introuvable :\n" + path)
            return
        self.source_path = os.path.abspath(path)
        self._save_options()
        mode = self.settings["mode"]
        if mode == "regular" and self.media_info is None:
            try:
                self.media_info = analyzer.probe(self.source_path)
            except Exception as exc:
                QMessageBox.warning(self, "Clip Cutter Auto", str(exc))
                return
        self.clips = []
        self._rebuild_clips_table()
        self._update_stats()
        self.analyze_cancel = threading.Event()
        self.analyze_btn.setEnabled(False)
        self.browse_btn.setEnabled(False)
        self.analyze_bar.setValue(0)
        self.analyze_status.setText("Analyse en cours…")
        self.clips_status.setText("Analyse en cours…")
        self.analyze_worker = AnalyzeWorker(
            self.source_path, int(self.settings["count"]), float(self.settings["duration"]),
            mode, self.settings["sensitivity"], self.analyze_cancel, self,
        )
        self.analyze_worker.progress.connect(self._on_analyze_progress)
        self.analyze_worker.done.connect(self._on_analyze_done)
        self.analyze_worker.failed.connect(self._on_analyze_failed)
        self.analyze_worker.cancelled.connect(self._on_analyze_cancelled)
        self.analyze_worker.start()

    def _on_analyze_progress(self, pct: float, text: str) -> None:
        self.analyze_bar.setValue(int(max(0, min(100, pct))))
        self.analyze_status.setText(text)

    def _finish_analyze_ui(self) -> None:
        self.analyze_btn.setEnabled(True)
        self.browse_btn.setEnabled(True)

    def _on_analyze_done(self, result: analyzer.AnalysisResult) -> None:
        self._finish_analyze_ui()
        self.media_info = result.info
        self.clips = []
        for hl in result.highlights:
            self.clips.append(ClipItem(
                id=self.next_clip_id, start=round(hl.start, 2), end=round(hl.end, 2),
                score=hl.score, reason=hl.reason,
            ))
            self.next_clip_id += 1
        self._rebuild_clips_table()
        self._update_stats()
        count = len(self.clips)
        self.analyze_bar.setValue(100)
        self.analyze_status.setText(f"{count} moment(s) fort(s) détecté(s).")
        self.clips_status.setText(
            f"{count} clip(s) proposé(s) pour « {result.info.title} » — cochez puis exportez."
            if count else "Aucun moment fort trouvé — ajoutez un clip manuel ou changez de mode."
        )
        self.analyze_worker = None
        self.switch_page(1)

    def _on_analyze_failed(self, message: str) -> None:
        self._finish_analyze_ui()
        self.analyze_status.setText("Échec de l'analyse.")
        self.analyze_worker = None
        QMessageBox.warning(self, "Clip Cutter Auto", "L'analyse a échoué :\n" + message)

    def _on_analyze_cancelled(self) -> None:
        self._finish_analyze_ui()
        self.analyze_status.setText("Analyse annulée.")
        self.analyze_worker = None

    # ------------------------------------------------------------------
    # Clip list management
    # ------------------------------------------------------------------
    def _rebuild_clips_table(self) -> None:
        self._building_clips = True
        try:
            self.clips_table.setRowCount(len(self.clips))
            state_text = {"ready": "Prêt", "running": "Export…", "done": "Terminé", "cancelled": "Annulé", "error": "Erreur"}
            for row, clip in enumerate(self.clips):
                num = QTableWidgetItem(f"{row + 1:02d}")
                num.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                num.setCheckState(Qt.Checked if clip.selected else Qt.Unchecked)
                num.setData(Qt.UserRole, clip.id)
                self.clips_table.setItem(row, 0, num)
                self.clips_table.setItem(row, 1, QTableWidgetItem(fmt_clock(clip.start)))
                self.clips_table.setItem(row, 2, QTableWidgetItem(fmt_clock(clip.end)))
                self.clips_table.setItem(row, 3, QTableWidgetItem(f"{clip.end - clip.start:.0f} s"))
                self.clips_table.setItem(row, 4, QTableWidgetItem(f"{clip.score:.0f}" if clip.score > 0 else "—"))
                self.clips_table.setItem(row, 5, QTableWidgetItem(clip.reason))
                state_label = state_text.get(clip.state, "Prêt")
                if clip.state == "running":
                    state_label += f" {clip.percent:.0f} %"
                self.clips_table.setItem(row, 6, QTableWidgetItem(state_label))
                self.clips_table.setItem(row, 7, QTableWidgetItem(os.path.basename(clip.filepath) if clip.filepath else ""))
        finally:
            self._building_clips = False
        self._recolor_states()

    def _update_clip_row(self, row: int) -> None:
        if row < 0 or row >= len(self.clips):
            return
        clip = self.clips[row]
        self._building_clips = True
        try:
            state_text = {"ready": "Prêt", "running": "Export…", "done": "Terminé", "cancelled": "Annulé", "error": "Erreur"}
            state_label = state_text.get(clip.state, "Prêt")
            if clip.state == "running":
                state_label += f" {clip.percent:.0f} %"
            item = self.clips_table.item(row, 6)
            if item is not None:
                item.setText(state_label)
            file_item = self.clips_table.item(row, 7)
            if file_item is not None:
                file_item.setText(os.path.basename(clip.filepath) if clip.filepath else "")
        finally:
            self._building_clips = False
        self._recolor_states()

    def _on_clip_item_changed(self, item: QTableWidgetItem) -> None:
        if self._building_clips or item.column() != 0:
            return
        row = item.row()
        if 0 <= row < len(self.clips):
            self.clips[row].selected = item.checkState() == Qt.Checked
            self._update_stats()

    def _on_clip_double_clicked(self, row: int, col: int) -> None:
        if row < 0 or row >= len(self.clips):
            return
        clip = self.clips[row]
        if col in (1, 2):
            if self.export_worker is not None and self.export_worker.isRunning():
                return
            label = "Début" if col == 1 else "Fin"
            current = fmt_clock(clip.start if col == 1 else clip.end)
            text, ok = QInputDialog.getText(
                self, "Ajuster le clip", f"{label} du clip {row + 1} (mm:ss ou secondes) :", text=current
            )
            if not ok:
                return
            value = parse_timecode(text)
            if value is None:
                QMessageBox.warning(self, "Clip Cutter Auto", "Valeur invalide. Exemples : 01:23 ou 83.")
                return
            limit = self.media_info.duration if self.media_info else max(clip.end, value)
            if col == 1:
                if value >= clip.end or value < 0:
                    QMessageBox.warning(self, "Clip Cutter Auto", "Le début doit être avant la fin.")
                    return
                clip.start = round(value, 2)
            else:
                if value <= clip.start or value > limit + 0.5:
                    QMessageBox.warning(self, "Clip Cutter Auto", "La fin doit être après le début et dans la vidéo.")
                    return
                clip.end = round(min(value, limit), 2)
            clip.state = "ready"
            clip.percent = 0.0
            self._rebuild_clips_table()
        elif col == 7 and clip.filepath:
            self._open_path(clip.filepath)

    def _toggle_select_all(self) -> None:
        if not self.clips:
            return
        target = not all(c.selected for c in self.clips)
        for clip in self.clips:
            clip.selected = target
        self._rebuild_clips_table()
        self._update_stats()

    def _add_manual_clip(self) -> None:
        if self.export_worker is not None and self.export_worker.isRunning():
            return
        limit = self.media_info.duration if self.media_info else 600.0
        start_text, ok = QInputDialog.getText(
            self, "Clip manuel", f"Début du clip (mm:ss ou secondes, vidéo {fmt_clock(limit)}) :", text="00:00"
        )
        if not ok:
            return
        start = parse_timecode(start_text)
        if start is None or start >= limit:
            QMessageBox.warning(self, "Clip Cutter Auto", "Début invalide.")
            return
        end_default = fmt_clock(min(limit, start + 30))
        end_text, ok = QInputDialog.getText(
            self, "Clip manuel", "Fin du clip (mm:ss ou secondes) :", text=end_default
        )
        if not ok:
            return
        end = parse_timecode(end_text)
        if end is None or end <= start or end > limit + 0.5:
            QMessageBox.warning(self, "Clip Cutter Auto", "Fin invalide (doit être après le début et dans la vidéo).")
            return
        clip = ClipItem(
            id=self.next_clip_id, start=round(start, 2), end=round(min(end, limit), 2),
            score=0.0, reason="Clip manuel",
        )
        self.next_clip_id += 1
        self.clips.append(clip)
        self.clips.sort(key=lambda c: c.start)
        self._rebuild_clips_table()
        self._update_stats()
        self.clips_status.setText(f"{len(self.clips)} clip(s) dans la sélection.")

    def _remove_selected_clips(self) -> None:
        if self.export_worker is not None and self.export_worker.isRunning():
            return
        rows = sorted({item.row() for item in self.clips_table.selectedItems()}, reverse=True)
        if not rows:
            return
        for row in rows:
            if 0 <= row < len(self.clips):
                self.clips.pop(row)
        self._rebuild_clips_table()
        self._update_stats()
        if not self.clips:
            self.clips_status.setText("Aucun clip — analysez une vidéo dans l'onglet Découper.")

    def _update_stats(self) -> None:
        total = len(self.clips)
        done = sum(1 for c in self.clips if c.state == "done")
        selected = sum(1 for c in self.clips if c.selected)
        self.stats_label.setText(f"{total} détecté(s) · {selected} coché(s) · {done} exporté(s)")

    # ------------------------------------------------------------------
    # Export
    # ------------------------------------------------------------------
    def start_export(self) -> None:
        if self.export_worker is not None and self.export_worker.isRunning():
            return
        if not self.source_path or not os.path.isfile(self.source_path):
            QMessageBox.information(self, "Clip Cutter Auto", "Analysez d'abord une vidéo.")
            return
        self._save_options()
        out_dir = self.settings.get("output_dir", "").strip() or config.default_output_dir()
        self.settings["output_dir"] = out_dir
        os.makedirs(out_dir, exist_ok=True)
        jobs: list[tuple[int, int, float, float]] = []
        index = 0
        for clip in self.clips:
            index += 1
            if not clip.selected:
                continue
            jobs.append((clip.id, index, clip.start, clip.end))
            clip.state = "ready"
            clip.percent = 0.0
            clip.filepath = ""
            clip.error = ""
        if not jobs:
            QMessageBox.information(self, "Clip Cutter Auto", "Cochez au moins un clip à exporter.")
            return
        source_w = self.media_info.width if self.media_info else 1920
        source_h = self.media_info.height if self.media_info else 1080
        options = clipper.ExportOptions(
            source_path=self.source_path,
            fmt=self.settings["format"], framing=self.settings["framing"],
            quality=self.settings["quality"], subs_mode=self.settings["subs_mode"],
            sub_file=self.settings.get("sub_file", ""),
            whisper_model=self.settings.get("whisper_model", "small"),
            overlay_title=self.settings.get("overlay_title", ""),
            output_dir=out_dir, source_width=source_w, source_height=source_h,
        )
        options.source_path = self.source_path
        self.export_cancel = threading.Event()
        self.export_btn.setEnabled(False)
        self.cancel_export_btn.setVisible(True)
        self.export_bar.setValue(0)
        self.export_label.setText(f"Export de {len(jobs)} clip(s)…")
        self.clips_status.setText(f"Export en cours — {len(jobs)} clip(s) vers {out_dir}")
        self._rebuild_clips_table()
        self.export_worker = ExportWorker(jobs, options, self.export_cancel, self)
        self.export_worker.clipProgress.connect(self._on_clip_progress)
        self.export_worker.clipFinished.connect(self._on_clip_finished)
        self.export_worker.allFinished.connect(self._on_all_exported)
        self.export_jobs_count = len(jobs)
        self.export_run_options = options
        self.export_worker.start()
        self.switch_page(1)

    def _clip_row(self, clip_id: int) -> int:
        for row, clip in enumerate(self.clips):
            if clip.id == clip_id:
                return row
        return -1

    def _on_clip_progress(self, clip_id: int, pct: float, _text: str) -> None:
        row = self._clip_row(clip_id)
        if row < 0:
            return
        clip = self.clips[row]
        clip.state = "running"
        clip.percent = pct
        self._update_clip_row(row)
        running = [c.percent for c in self.clips if c.selected]
        avg = sum(running) / max(1, len(running))
        # Blend finished clips at 100 %.
        total = self.export_jobs_count if hasattr(self, "export_jobs_count") else len(running)
        done_count = sum(1 for c in self.clips if c.selected and c.state == "done")
        overall = ((done_count * 100.0) + avg) / max(1, total)
        self.export_bar.setValue(int(max(0, min(100, overall))))
        self.export_label.setText(f"Export clip {clip_id} — {pct:.0f} %")

    def _on_clip_finished(self, clip_id: int, state: str, payload: str) -> None:
        row = self._clip_row(clip_id)
        if row < 0:
            return
        clip = self.clips[row]
        clip.state = state
        if state == "done":
            clip.filepath = payload
            clip.percent = 100.0
        elif state == "error":
            clip.error = payload
        self._update_clip_row(row)
        self._update_stats()

    def _on_all_exported(self) -> None:
        self.export_btn.setEnabled(True)
        self.cancel_export_btn.setVisible(False)
        done = [c for c in self.clips if c.state == "done"]
        errors = [c for c in self.clips if c.state == "error"]
        cancelled = [c for c in self.clips if c.state == "cancelled"]
        self.export_bar.setValue(100 if not errors and not cancelled else self.export_bar.value())
        parts = [f"{len(done)} clip(s) exporté(s)"]
        if errors:
            parts.append(f"{len(errors)} erreur(s)")
        if cancelled:
            parts.append(f"{len(cancelled)} annulé(s)")
        self.export_label.setText(" · ".join(parts) + ".")
        self.clips_status.setText(self.export_label.text() + f" Dossier : {self.settings.get('output_dir', '')}")
        self._update_stats()
        if done:
            entry = {
                "finished_at": time.time(),
                "title": self.media_info.title if self.media_info else os.path.splitext(os.path.basename(self.source_path))[0],
                "source": self.source_path,
                "format": f"{self.settings['format']} · {self.settings['framing']}",
                "count": len(done),
                "folder": self.settings.get("output_dir", ""),
            }
            self.history_entries.append(entry)
            self.settings["history"] = self.history_entries
            config.save(self.settings)
            self._refresh_history_table()
        self.export_worker = None

    def _cancel_export(self) -> None:
        self.export_cancel.set()
        self.cancel_export_btn.setEnabled(False)
        self.export_label.setText("Annulation en cours…")
        self.cancel_export_btn.setEnabled(True)

    # ------------------------------------------------------------------
    # History / opening paths
    # ------------------------------------------------------------------
    def _refresh_history_table(self) -> None:
        entries = list(self.history_entries)
        self.history_table.setRowCount(len(entries))
        for row, entry in enumerate(entries):
            try:
                stamp = datetime.fromtimestamp(float(entry.get("finished_at", 0))).strftime("%d/%m/%Y %H:%M")
            except (TypeError, ValueError, OSError):
                stamp = ""
            self.history_table.setItem(row, 0, QTableWidgetItem(stamp))
            self.history_table.setItem(row, 1, QTableWidgetItem(str(entry.get("title", ""))))
            self.history_table.setItem(row, 2, QTableWidgetItem(str(entry.get("format", ""))))
            self.history_table.setItem(row, 3, QTableWidgetItem(str(entry.get("count", ""))))
            self.history_table.setItem(row, 4, QTableWidgetItem(str(entry.get("folder", ""))))

    def _open_history_folder(self) -> None:
        row = self.history_table.currentRow()
        if row < 0 or row >= len(self.history_entries):
            return
        folder = self.history_entries[row].get("folder", "")
        if folder and os.path.isdir(folder):
            self._open_path(folder)

    def _clear_history(self) -> None:
        if not self.history_entries:
            return
        answer = QMessageBox.question(
            self, "Clip Cutter Auto", "Effacer tout l'historique des exports ?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if answer == QMessageBox.Yes:
            self.history_entries = []
            self.settings["history"] = []
            config.save(self.settings)
            self._refresh_history_table()

    def _open_path(self, path: str) -> None:
        try:
            if os.path.isdir(path):
                os.startfile(path)  # type: ignore[attr-defined]
            elif os.path.isfile(path):
                os.startfile(os.path.dirname(path))  # type: ignore[attr-defined]
        except Exception:
            pass

    def _open_output_dir(self) -> None:
        out_dir = self.settings.get("output_dir", "").strip() or config.default_output_dir()
        os.makedirs(out_dir, exist_ok=True)
        self._open_path(out_dir)

    def _browse_dir(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Choisir le dossier de destination", self.settings.get("output_dir", ""))
        if folder:
            self.settings["output_dir"] = folder
            config.save(self.settings)

    def _browse_settings_dir(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Choisir le dossier de destination", self.settings_dir_edit.text() or "")
        if folder:
            self.settings_dir_edit.setText(folder)

    # ------------------------------------------------------------------
    # Drag & drop + close
    # ------------------------------------------------------------------
    def dragEnterEvent(self, event) -> None:
        mime = event.mimeData()
        if mime.hasUrls():
            for url in mime.urls():
                if url.isLocalFile() and os.path.splitext(url.toLocalFile())[1].lower() in VIDEO_EXTS:
                    event.acceptProposedAction()
                    return
        event.ignore()

    def dropEvent(self, event) -> None:
        for url in event.mimeData().urls():
            if url.isLocalFile():
                path = url.toLocalFile()
                if os.path.splitext(path)[1].lower() in VIDEO_EXTS:
                    self.set_source(path)
                    self.switch_page(0)
                    break
        event.acceptProposedAction()

    def closeEvent(self, event) -> None:
        self._save_options()
        self.analyze_cancel.set()
        self.export_cancel.set()
        if self.analyze_worker is not None:
            self.analyze_worker.wait(2500)
        if self.export_worker is not None:
            self.export_worker.wait(3500)
        config.save(self.settings)
        super().closeEvent(event)


# --------------------------------------------------------------------------
# Stylesheet — light green background, red accents, dark mode
# --------------------------------------------------------------------------

_CSS_TEMPLATE = """
* { font-family: "Segoe UI", system-ui, sans-serif; }
QMainWindow, QWidget { background: $bg; color: $text; font-size: 13px; }
QLabel { background: transparent; }
#sidebar { background: $sidebar; border-right: 1px solid $border; }
#content { background: $bg; }
#logo { font-size: 21px; font-weight: 900; letter-spacing: 3px; color: $text; }
#tagline { font-size: 11px; color: $muted; letter-spacing: 0.4px; }
#navBtn {
  text-align: left; padding: 11px 12px; border: none; border-radius: 9px;
  background: transparent; color: $nav_text; font-weight: 600; font-size: 13px;
}
#navBtn:hover { background: $hover_bg; color: $text; }
#navBtn:checked { background: $accent_bg; color: $accent; border-left: 3px solid $accent; padding-left: 9px; }
#statsBox { background: $accent_bg_soft; border: 1px solid $accent_border; border-radius: 12px; }
#statsCaption { font-size: 9px; letter-spacing: 1.2px; color: $muted; font-weight: 700; }
#statsValue { font-size: 12px; font-weight: 700; color: $accent; }
#pageTitle { font-size: 24px; font-weight: 800; letter-spacing: 0.3px; }
#pageSub { font-size: 12.5px; color: $muted; }
#card { background: $card; border: 1px solid $border; border-radius: 14px; }
#cardTitle { font-size: 15px; font-weight: 700; }
#cardDetail { color: $muted; font-size: 12px; }
#fieldLabel { color: $muted; font-size: 11px; font-weight: 700; letter-spacing: 0.4px; }
#engineCaption { font-family: Consolas, monospace; font-size: 10px; font-weight: 700; letter-spacing: 0.8px; color: $muted; }
QPushButton {
  background: $btn_bg; color: $text; border: 1px solid $border_strong;
  border-radius: 9px; padding: 8px 13px; font-weight: 600;
}
QPushButton:hover { background: $btn_hover; border-color: $border_hover; }
QPushButton:disabled { color: $disabled; background: $btn_disabled; border-color: $border; }
#primary { background: $accent; color: $accent_text; border: none; font-weight: 800; }
#primary:hover { background: $accent_hover; }
#primary:disabled { background: $accent_disabled; color: $disabled; }
#danger { color: $danger_text; border-color: $danger_border; background: $danger_bg; }
#danger:hover { background: $danger_bg_hover; }
#ghost { background: transparent; color: $ghost_text; }
#ghost:hover { background: $hover_bg; }
QLineEdit, QComboBox, QSpinBox {
  background: $input; border: 1px solid $border_strong; border-radius: 9px;
  padding: 8px 10px; color: $text; selection-background-color: $accent; selection-color: $accent_text;
}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus { border-color: $accent_border; }
#pathEdit { font-family: Consolas, monospace; font-size: 12px; }
QComboBox::drop-down { border: none; width: 24px; }
QComboBox QAbstractItemView {
  background: $card; color: $text; border: 1px solid $border_strong;
  selection-background-color: $accent_bg; selection-color: $accent;
}
QCheckBox { spacing: 8px; color: $text; }
QRadioButton { spacing: 8px; padding: 3px 0; }
QProgressBar { background: $card; border: none; border-radius: 4px; }
QProgressBar::chunk { background: $progress; border-radius: 4px; }
#statusLine { color: $muted; font-size: 12px; }
QTableWidget {
  background: $input; alternate-background-color: $alt_row; border: 1px solid $border;
  border-radius: 11px; gridline-color: $gridline; color: $text;
  selection-background-color: $selection_bg; selection-color: $selection_text;
}
QHeaderView::section {
  background: $card; color: $muted; border: none; border-bottom: 1px solid $border_strong;
  padding: 8px 10px; font-family: Consolas, monospace; font-size: 10.5px; font-weight: 700;
  letter-spacing: 0.8px;
}
QTableWidget::item { padding: 6px 8px; }
QScrollBar:vertical { background: transparent; width: 10px; margin: 2px; }
QScrollBar::handle:vertical { background: $scroll; border-radius: 4px; min-height: 30px; }
QScrollBar::handle:vertical:hover { background: $scroll_hover; }
QScrollBar::add-line, QScrollBar::sub-line { height: 0; }
QScrollBar:horizontal { background: transparent; height: 10px; margin: 2px; }
QScrollBar::handle:horizontal { background: $scroll; border-radius: 4px; min-width: 30px; }
QToolTip { background: $card; color: $text; border: 1px solid $border_strong; padding: 5px 7px; }
QMessageBox { background: $card; }
#okLine { color: $ok_text; font-size: 12px; font-weight: 600; }
#warnLine { color: $warn_text; font-size: 12px; }
#footerBar { background: $card; border: 1px solid $border; border-radius: 10px; }
#shieldBadge {
  background: $protect_bg; color: $protect_text; border: 1px solid $protect_border;
  border-radius: 999px; padding: 3px 10px; font-size: 10.5px; font-weight: 800; letter-spacing: 0.6px;
}
#footerNote { color: $muted; font-size: 11.5px; }
#creditLabel { color: $text; font-size: 11.5px; font-weight: 700; }
"""

_PALETTES = {
    "light": {
        "bg": "#eef9ef", "sidebar": "#f8fdf8", "card": "#ffffff", "text": "#152a1c",
        "muted": "#566d5d", "disabled": "#9fb3a4", "border": "rgba(30,110,60,0.16)",
        "border_strong": "rgba(30,110,60,0.28)", "border_hover": "rgba(30,110,60,0.48)",
        "nav_text": "#33513d", "hover_bg": "rgba(214,40,74,0.08)",
        "accent": "#d6284a", "accent_bg": "rgba(214,40,74,0.10)",
        "accent_bg_soft": "rgba(214,40,74,0.07)", "accent_border": "rgba(214,40,74,0.40)",
        "accent_text": "#ffffff", "accent_hover": "#e53a5b", "accent_disabled": "#e8b4bf",
        "btn_bg": "#ffffff", "btn_hover": "#eaf7ec", "btn_disabled": "#f1f8f2",
        "danger_text": "#b3182f", "danger_border": "rgba(179,24,47,0.35)",
        "danger_bg": "rgba(179,24,47,0.06)", "danger_bg_hover": "rgba(179,24,47,0.14)",
        "ghost_text": "#2f4a38", "input": "#ffffff", "alt_row": "#f5fbf5",
        "selection_bg": "rgba(214,40,74,0.14)", "selection_text": "#152a1c",
        "gridline": "rgba(30,110,60,0.08)", "progress": "#d6284a",
        "scroll": "rgba(30,110,60,0.26)", "scroll_hover": "rgba(30,110,60,0.46)",
        "ok_text": "#1d6b30",
        "protect_bg": "rgba(34,140,60,0.10)", "protect_border": "rgba(34,140,60,0.32)",
        "protect_text": "#1d6b30",
        "warn_text": "#9a5b00",
    },
    "dark": {
        "bg": "#08120d", "sidebar": "#0b1812", "card": "#0f2018", "text": "#e9f7ee",
        "muted": "#86a595", "disabled": "#57705f", "border": "rgba(130,200,160,0.14)",
        "border_strong": "rgba(130,200,160,0.28)", "border_hover": "rgba(130,200,160,0.5)",
        "nav_text": "#93b0a0", "hover_bg": "rgba(255,80,110,0.08)",
        "accent": "#ff4d6d", "accent_bg": "rgba(255,77,109,0.14)",
        "accent_bg_soft": "rgba(255,77,109,0.07)", "accent_border": "rgba(255,77,109,0.42)",
        "accent_text": "#ffffff", "accent_hover": "#ff6a86", "accent_disabled": "#5c2833",
        "btn_bg": "#12261c", "btn_hover": "#1a3527", "btn_disabled": "#0d1c15",
        "danger_text": "#ff9caa", "danger_border": "rgba(255,98,119,0.42)",
        "danger_bg": "rgba(255,98,119,0.09)", "danger_bg_hover": "rgba(255,98,119,0.2)",
        "ghost_text": "#a8c7b6", "input": "#07100b", "alt_row": "#0a1710",
        "selection_bg": "rgba(255,77,109,0.20)", "selection_text": "#ffe7ec",
        "gridline": "rgba(130,200,160,0.08)", "progress": "#ff4d6d",
        "scroll": "rgba(130,200,160,0.24)", "scroll_hover": "rgba(130,200,160,0.42)",
        "ok_text": "#7fe0a6",
        "protect_bg": "rgba(90,220,130,0.08)", "protect_border": "rgba(90,220,130,0.25)",
        "protect_text": "#b5e8c2",
        "warn_text": "#ffb84d",
    },
}


def build_stylesheet(dark: bool) -> str:
    return Template(_CSS_TEMPLATE).substitute(_PALETTES["dark" if dark else "light"])


# --------------------------------------------------------------------------
# Self-test + main
# --------------------------------------------------------------------------

def run_self_test(report_path: str) -> int:
    lines: list[str] = []
    ok = True
    for name in ("config", "analyzer", "clipper", "subtitles"):
        try:
            module = __import__(name)
            lines.append(f"import {name}: OK ({getattr(module, '__file__', 'frozen')})")
        except Exception as exc:
            ok = False
            lines.append(f"import {name}: FAIL {type(exc).__name__}: {exc}")
    try:
        import PySide6
        lines.append(f"PySide6: {PySide6.__version__}")
    except Exception as exc:
        ok = False
        lines.append(f"PySide6: FAIL {exc}")
    ff = analyzer.ffmpeg_path()
    lines.append(f"ffmpeg: {ff or 'absent'}")
    lines.append(f"whisper: {'faster-whisper installe' if subtitles.whisper_available() else 'absent (optionnel)'}")
    settings = config.load()
    lines.append(f"settings: theme={settings.get('theme')} format={settings.get('format')} count={settings.get('count')}")
    lines.append(f"version: {APP_VERSION}")
    try:
        with open(report_path, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
    except OSError:
        return 2
    return 0 if ok else 1


def main() -> int:
    if "--self-test" in sys.argv:
        idx = sys.argv.index("--self-test")
        target = sys.argv[idx + 1] if len(sys.argv) > idx + 1 else os.path.join(config.config_dir(), "self-test.txt")
        return run_self_test(target)
    app = QApplication(sys.argv)
    app.setApplicationName("Clip Cutter Auto")
    app.setApplicationVersion(APP_VERSION)
    icon = resource_path("assets", "icon.ico")
    if os.path.isfile(icon):
        app.setWindowIcon(QIcon(icon))
    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
