"""The main application window: a three-pane shell.

    +------------------------------------------------------------+
    | Toolbar: [Import] [Scan]   [search...........]   [Settings]|
    +---------------------------+--------------------------------+
    | Library table             | Detail / tag panel (editable)  |
    +---------------------------+--------------------------------+
    | Player bar: waveform + transport (Phase 4)                 |
    +------------------------------------------------------------+
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Optional

from PySide6.QtCore import Qt, QThreadPool
from PySide6.QtGui import QColor, QIcon, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSlider,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

from app.db import Database
from app.theme import COLORS
from app.services import importer, renamer
from app.ui.autoplace_dialog import AutoPlaceDialog
from app.ui.batch_rename_dialog import BatchRenameDialog
from app.ui.batch_tag_dialog import BatchTagDialog
from app.ui.stretch_editor_dialog import StretchEditorDialog
from app.branding import APP_NAME, icon_path, logo_path
from app.ui.collapsible import CollapsibleSection
from app.ui.daw_window import DawModeWindow
from app.ui.detail_panel import DetailPanel
from app.ui.duplicates_dialog import DuplicatesDialog
from app.ui.layers_panel import LayersPanel
from app.ui.progress_panel import ProgressPanel
from app.ui.player import AudioPlayer
from app.ui.settings_dialog import SettingsDialog
from app.ui.tag_panel import TagLibraryPanel
from app.ui.widgets import WaveformWidget
from app.workers import (
    AnalysisRunnable,
    BatchRunnable,
    BatchSignals,
    ExportRunnable,
    ExportSignals,
    FunctionExportRunnable,
    InstallRunnable,
    InstallSignals,
    StemRunnable,
    StemSignals,
    UpdateChecker,
    WorkerSignals,
)
from app import config, recovery, updater
from app.version import __version__
from core import artwork as core_artwork
from core import exports as core_exports
from core import fingerprint as core_fingerprint
from core import autoplace as core_autoplace
from core import layers as core_layers
from core import stretch as core_stretch
from core import manifest as core_manifest
from core import stems as core_stems
from core import metadata as core_metadata
from core import naming as core_naming
from core import pipeline
from core import placement as core_placement
from core import waveform as wf
from core.models import Placement, TaggingConfig

_COLUMNS = ["Title", "BPM", "Key", "Genre", "Mood", "Status"]


class MainWindow(QMainWindow):
    def __init__(self, db_path: str = "library.db"):
        super().__init__()
        self.db = Database(db_path)
        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(QIcon(icon_path()))
        self.resize(1180, 720)

        # Background analysis
        self.pool = QThreadPool.globalInstance()
        self.signals = WorkerSignals()
        self.signals.started.connect(self._on_analysis_started)
        self.signals.beat_analyzed.connect(self._on_analyzed)
        self.signals.error.connect(self._on_analysis_error)
        self.signals.progress.connect(self._on_progress)
        self._analysis_total = 0
        self._analysis_done = 0

        # Export worker
        self.export_signals = ExportSignals()
        self.export_signals.done.connect(self._on_export_done)
        self.export_signals.error.connect(self._on_export_error)
        self._exporting = False

        # Stretched-tag audition: render off the UI thread, play when ready.
        self.audition_signals = ExportSignals()
        self.audition_signals.done.connect(self._on_audition_ready)
        self.audition_signals.error.connect(
            lambda m: self.statusBar().showMessage(f"Preview failed: {m}", 3000))
        self._pending_audition_volume = 1.0

        # Tag placement state (Phase 5)
        self._active_tag = None
        self._placements: list = []          # list[core.models.Placement]
        self._beat_bpm = None                # current beat's BPM (for tempo match)
        self._stretch_cache: dict = {}       # (path,ratio,pp) -> rendered wav path
        self._edited_ids: set = set()        # beats with unsaved edits (green rows)
        self._layers: dict = {}              # tag_path -> layer props
        self._beat_duration_sec = 0.0
        self._current_path = None
        self._current_beat_id = None
        self._drop_sec = None
        self._hook_start = None
        # Live tag audition during playback
        self._fired_tags: set = set()
        self._last_pos_sec = 0.0

        self._build_toolbar()
        self._build_body()
        self._build_player_bar()
        self.statusBar().showMessage("Ready")

        # Update checking (GitHub releases)
        self.update_checker = UpdateChecker()
        self.update_checker.checked.connect(self._on_update_checked)
        self._manual_update_check = False
        self.install_signals = ExportSignals()
        self.install_signals.done.connect(self._on_installer_ready)
        self.install_signals.error.connect(self._on_installer_error)
        self.batch_signals = BatchSignals()
        self.batch_signals.progress.connect(self._on_batch_progress)
        self.batch_signals.result.connect(self._on_batch_result)
        self.batch_signals.finished.connect(self._on_batch_finished)
        self._batch_ok = self._batch_fail = 0
        self._batch_folder = None
        # Stem separation
        self.stem_engine = core_stems.get_engine("Demucs", config.demucs_model())
        self.stem_signals = StemSignals()
        self.stem_signals.done.connect(self._on_stem_done)
        self.stem_signals.error.connect(self._on_stem_error)
        self.install_progress_signals = InstallSignals()
        self.install_progress_signals.line.connect(lambda s: self.progress.log_line(s))
        self.install_progress_signals.finished.connect(self._on_install_finished)
        self._stem_jobs = []
        self._stem_total = self._stem_done = self._stem_ok = self._stem_fail = 0
        self._install_then = None

        self.refresh_library()
        self._startup_scan()          # auto-pick-up new files from watched folders
        self.analyze_pending()
        self._update_duplicate_indicator()
        self._startup_safety()        # rolling DB backup + crash-recovery prompt

        repo = config.update_repo()
        # Silent startup check when configured; skipped under the offscreen test
        # platform so the suite never makes network calls.
        if repo and os.environ.get("QT_QPA_PLATFORM") != "offscreen":
            self.update_checker.check_async(repo, __version__)

    # -- construction ------------------------------------------------------

    def _build_toolbar(self) -> None:
        tb = QToolBar()
        tb.setMovable(False)
        self.addToolBar(tb)

        logo = QLabel()
        pm = QPixmap(logo_path())
        if not pm.isNull():
            logo.setPixmap(pm.scaledToHeight(26, Qt.SmoothTransformation))
            logo.setContentsMargins(2, 0, 4, 0)
            tb.addWidget(logo)
        brand = QLabel(APP_NAME)
        brand.setObjectName("Heading")
        brand.setContentsMargins(0, 0, 10, 0)
        tb.addWidget(brand)

        self.btn_import = QPushButton("Import Beats")
        self.btn_import.setObjectName("Primary")
        self.btn_scan = QPushButton("Scan Folder")
        self.btn_batch = QPushButton("Batch ▾")
        batch_menu = QMenu(self.btn_batch)
        batch_menu.addAction("Detect BPM / Key", self._batch_detect)
        batch_menu.addAction("Rescan Library (fill missing)", self._rescan_library)
        batch_menu.addAction("Rename Files…", self._batch_rename)
        batch_menu.addAction("Auto-Place Tags…", self._on_autoplace)
        batch_menu.addAction("Batch Tag (manual times)…", self._batch_tag)
        batch_menu.addAction("Export Tagged Previews", self._batch_export_previews)
        batch_menu.addAction("Generate Buyer Packages", self._batch_buyer_packages)
        batch_menu.addAction("Split Stems", self._split_stems)
        batch_menu.addSeparator()
        batch_menu.addAction("Clear All Tags…", self._batch_clear_tags)
        self.btn_batch.setMenu(batch_menu)
        self.btn_duplicates = QPushButton("Duplicates")
        self.btn_daw = QPushButton("DAW Mode")
        tb.addWidget(self.btn_import)
        tb.addWidget(self.btn_scan)
        tb.addWidget(self.btn_batch)
        tb.addWidget(self.btn_duplicates)
        tb.addWidget(self.btn_daw)

        self.search = QLineEdit()
        self.search.setPlaceholderText("Search title, genre, mood, key, tag…")
        self.search.setClearButtonEnabled(True)
        self.search.setMinimumWidth(260)
        tb.addWidget(self.search)

        spacer = QWidget()
        spacer.setSizePolicy(spacer.sizePolicy().horizontalPolicy().Expanding,
                             spacer.sizePolicy().verticalPolicy().Preferred)
        tb.addWidget(spacer)

        self.btn_save_json = QPushButton("💾 Save Changes to JSON")
        self.btn_save_json.setEnabled(False)
        self.btn_save_json.clicked.connect(self._save_changes_to_json)
        tb.addWidget(self.btn_save_json)

        self.btn_settings = QPushButton("Settings")
        tb.addWidget(self.btn_settings)
        self.btn_about = QPushButton("About")
        self.btn_about.clicked.connect(self._show_about)
        tb.addWidget(self.btn_about)

        self.btn_import.setToolTip("Add beat files to your library (files stay where they are)")
        self.btn_scan.setToolTip("Scan a folder and catalog any new beats found")
        self.btn_batch.setToolTip("Run actions on the selected beats: detect, rename, "
                                  "auto-place tags, export previews/packages, split stems")
        self.btn_duplicates.setToolTip("Find and clean up duplicate beats in your library")
        self.btn_daw.setToolTip("Open DAW Mode: mix the beat's stems and place tags")
        self.btn_settings.setToolTip("Producer name, folders, stem model, backups, updates")
        self.btn_about.setToolTip("Version and links")
        self.btn_save_json.setToolTip(
            "Write pending edits (metadata, tags, gain, marks) to the per-folder "
            "beats.json files. Enabled only when there are unsaved changes.")
        self.search.setToolTip("Filter the library by title, genre, mood, key, or tag")

        self.btn_import.clicked.connect(self._import_files)
        self.btn_scan.clicked.connect(self._scan_folder)
        self.btn_duplicates.clicked.connect(self._find_duplicates)
        self.btn_daw.clicked.connect(self._open_daw_mode)
        self.btn_settings.clicked.connect(self._open_settings)
        self._daw_windows = []
        self.search.textChanged.connect(lambda t: self.refresh_library(t))

    def _build_body(self) -> None:
        central = QWidget()
        root = QVBoxLayout(central)
        root.setContentsMargins(10, 6, 10, 10)
        root.setSpacing(8)

        self.split = QSplitter(Qt.Horizontal)

        self.table = QTableWidget(0, len(_COLUMNS))
        self.table.setHorizontalHeaderLabels(_COLUMNS)
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.Stretch)
        for i in range(1, len(_COLUMNS)):
            hh.setSectionResizeMode(i, QHeaderView.ResizeToContents)
        self.table.itemSelectionChanged.connect(self._on_selection)
        self.table.itemDoubleClicked.connect(self._on_row_double_clicked)
        self.table.itemChanged.connect(self._sync_select_all)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._table_context_menu)
        self.split.addWidget(self.table)

        self.detail = DetailPanel()
        self.detail.saved.connect(self._on_save)
        self.detail.rename_requested.connect(self._on_rename)
        self.detail.relocate_requested.connect(self._on_relocate)
        self.detail.set_artwork_requested.connect(self._set_artwork)
        self.detail.generate_artwork_requested.connect(self._generate_artwork)

        self.tag_panel = TagLibraryPanel(self.db)
        self.tag_panel.active_tag_changed.connect(self._on_active_tag)
        self.tag_panel.preview_tag_requested.connect(self._preview_active_tag)
        self.tag_panel.place_mode_changed.connect(self._on_place_mode)
        self.tag_panel.crop_mode_changed.connect(self._on_crop_mode)
        self.tag_panel.autoplace_requested.connect(self._on_autoplace)
        self.tag_panel.stretch_changed.connect(self._update_stretch_display)
        self.tag_panel.preview_stretch_requested.connect(self._preview_stretch)
        self.tag_panel.stretch_editor_requested.connect(self._open_stretch_editor)
        self.tag_panel.tag_at_drop_requested.connect(self._tag_at_drop)
        self.tag_panel.tag_at_hook_requested.connect(self._tag_at_hook)
        self.tag_panel.clear_requested.connect(self._on_clear_tags)
        self.tag_panel.export_tagged_preview_requested.connect(self._export_tagged_preview)
        self.tag_panel.export_clean_master_requested.connect(self._export_clean_master)
        self.tag_panel.export_tag_stem_requested.connect(self._export_tag_stem)
        self.tag_panel.export_buyer_package_requested.connect(self._export_buyer_package)
        # The panel selects its first tag during construction (before we were
        # connected), so capture that initial selection now.
        self._active_tag = self.tag_panel.active_tag()

        self.layers_panel = LayersPanel()
        self.layers_panel.layer_changed.connect(self._on_layer_changed)

        right = QSplitter(Qt.Vertical)
        right.addWidget(CollapsibleSection("Beat details", self.detail))
        right.addWidget(CollapsibleSection("Tag library", self.tag_panel))
        right.addWidget(CollapsibleSection("Layers", self.layers_panel))
        right.setStretchFactor(0, 3)
        right.setStretchFactor(1, 2)
        right.setStretchFactor(2, 1)

        # Scroll the (tall) right pane so it can shrink — otherwise its large
        # minimum height overflows the window and clips the player bar / log.
        right_scroll = QScrollArea()
        right_scroll.setWidgetResizable(True)
        right_scroll.setFrameShape(QFrame.NoFrame)
        right_scroll.setMinimumWidth(360)
        right_scroll.setWidget(right)
        self.split.addWidget(right_scroll)

        self.split.setStretchFactor(0, 3)
        self.split.setStretchFactor(1, 2)

        top = QHBoxLayout()
        self.select_all = QCheckBox("Select all")
        self.select_all.setTristate(True)
        self.select_all.clicked.connect(self._on_select_all_clicked)
        top.addWidget(self.select_all)
        top.addStretch(1)
        root.addLayout(top)
        root.addWidget(self.split, 1)

        self.progress = ProgressPanel()
        self.progress.cancelled.connect(self._cancel_analysis)
        root.addWidget(self.progress)

        self._root_layout = root
        self.setCentralWidget(central)

    def _build_player_bar(self) -> None:
        bar = QFrame()
        bar.setObjectName("Panel")
        bar.setFixedHeight(108)
        layout = QHBoxLayout(bar)

        self.btn_play = QPushButton("Play")
        self.btn_play.setObjectName("Accent")
        self.btn_play.setFixedWidth(80)
        self.btn_play.setEnabled(False)
        layout.addWidget(self.btn_play)

        self.now_playing = QLabel("—")
        self.now_playing.setObjectName("AccentLime")
        self.now_playing.setFixedWidth(150)
        self.now_playing.setWordWrap(True)
        layout.addWidget(self.now_playing)

        self.waveform = WaveformWidget()
        layout.addWidget(self.waveform, 1)

        self.time_label = QLabel("0:00 / 0:00")
        self.time_label.setObjectName("SubHeading")
        self.time_label.setFixedWidth(90)
        self.time_label.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.time_label)

        self.seek = QSlider(Qt.Horizontal)
        self.seek.setEnabled(False)
        self.seek.setFixedWidth(150)
        layout.addWidget(self.seek)

        self._root_layout.addWidget(bar)

        # Player + transport wiring
        self.player = AudioPlayer()
        self._duration_ms = 0
        self.btn_play.clicked.connect(self.player.toggle)
        self.player.position_changed.connect(self._on_position)
        self.player.duration_changed.connect(self._on_duration)
        self.player.playing_changed.connect(
            lambda playing: self.btn_play.setText("Pause" if playing else "Play")
        )
        self.seek.sliderMoved.connect(self.player.set_position)
        self.waveform.seek_requested.connect(self._seek_fraction)
        self.waveform.tag_placed.connect(self._place_tag_at_fraction)
        self.waveform.marker_removed.connect(self._remove_marker)
        self.waveform.marker_moved.connect(self._move_marker)
        self.waveform.clear_requested.connect(self._on_clear_tags)
        self.waveform.crop_changed.connect(self._on_crop_changed)

    # -- data --------------------------------------------------------------

    def refresh_library(self, search: str = "") -> None:
        keep_id = self._selected_beat_id()
        beats = self.db.list_beats(search=search or None)
        self.table.blockSignals(True)
        self.table.setRowCount(len(beats))
        row_for_id = {}
        for r, b in enumerate(beats):
            missing = importer.is_missing(b)
            status = "missing" if missing else (b["analysis_status"] or "")
            edited = b["id"] in self._edited_ids
            green = QColor(COLORS["edited"]) if edited else None
            values = [
                self._title_text(b),
                "" if b["bpm"] is None else f"{b['bpm']:g}",
                b["key"] or "",
                b["genre"] or "",
                b["mood"] or "",
                status,
            ]
            for col, val in enumerate(values):
                item = QTableWidgetItem(str(val))
                item.setData(Qt.UserRole, b["id"])
                if col == 0:  # checkbox lives on the Title cell
                    item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
                    item.setCheckState(Qt.Unchecked)
                if missing and col == 5:
                    item.setForeground(Qt.yellow)
                if green is not None:           # unsaved-edit row → green
                    item.setBackground(green)
                self.table.setItem(r, col, item)
            row_for_id[b["id"]] = r
        self.table.blockSignals(False)
        self._sync_select_all()
        self.statusBar().showMessage(f"{len(beats)} beat(s)")

        if keep_id in row_for_id:
            self.table.selectRow(row_for_id[keep_id])
        else:
            self.detail.clear()

    # -- background analysis ----------------------------------------------

    def _peaks_dir(self) -> Path:
        base = Path(self.db.path).resolve().parent if self.db.path != ":memory:" else Path.cwd()
        d = base / ".peaks"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _rescan_library(self) -> None:
        """Re-analyze present beats that are missing metadata (bpm/key/genre)."""
        missing = [
            b for b in self.db.list_beats()
            if not importer.is_missing(b) and (
                b["bpm"] is None or not b["key"] or not b["genre"]
                or b["analysis_status"] != "done")
        ]
        if not missing:
            self.statusBar().showMessage("All present beats already have metadata.", 3000)
            return
        for b in missing:
            self.db.update_beat(b["id"], analysis_status="pending")
        self.statusBar().showMessage(
            f"Rescanning {len(missing)} beat(s) for missing metadata…", 4000)
        self.analyze_pending()   # _on_analyzed refreshes each folder's beats.json

    def analyze_pending(self) -> None:
        """Queue background analysis for every un-analyzed, present beat."""
        pending = [
            b for b in self.db.list_beats()
            if (b["analysis_status"] in (None, "", "pending")) and not importer.is_missing(b)
        ]
        if not pending:
            return
        peaks_dir = self._peaks_dir()
        first_batch = self._analysis_total == 0
        self._analysis_total += len(pending)
        if first_batch:
            self.progress.begin("Analyzing", self._analysis_total)
        for b in pending:
            task = AnalysisRunnable(
                b["id"], b["file_path"], str(peaks_dir / f"{b['id']}.npy"), self.signals
            )
            self.pool.start(task)
        self._update_progress_message()

    def _startup_scan(self) -> None:
        """Re-scan remembered folders on launch; dedupe skips already-cataloged."""
        folders = config.watched_folders()
        if not folders:
            return
        total = 0
        changed = 0
        for folder in folders:
            try:
                total += importer.scan_folder(self.db, folder)
                changed += len(importer.rescan_changed(self.db, folder))
                core_manifest.refresh_under(self.db, folder)
            except NotADirectoryError:
                continue
        if total:
            self.refresh_library(self.search.text())
            self.statusBar().showMessage(
                f"Startup scan: {total} new beat(s) added (existing skipped)", 4000)
        if changed:
            self.statusBar().showMessage(
                f"{changed} changed file(s) queued for re-analysis", 4000)
        if total or changed:
            self.analyze_pending()

    def _update_duplicate_indicator(self) -> None:
        """Light up the Duplicates button (orange + count) when dupes exist."""
        items = [(b["id"], b["fingerprint"]) for b in self.db.list_beats()
                 if b["fingerprint"] and not b["ignored"]]
        groups = core_fingerprint.group_duplicates(items)
        if groups:
            self.btn_duplicates.setText(f"Duplicates ({len(groups)})")
            self.btn_duplicates.setStyleSheet(
                "background-color: #FFB454; color: #1A1A1A; font-weight: 600;")
        else:
            self.btn_duplicates.setText("Duplicates")
            self.btn_duplicates.setStyleSheet("")

    def _on_analysis_started(self, beat_id: int) -> None:
        row = self.db.get_beat(beat_id)
        name = row["filename"] if row else str(beat_id)
        n = min(self._analysis_done + 1, self._analysis_total)
        self.progress.update(self._analysis_done, self._analysis_total,
                             f"Analyzing {n} of {self._analysis_total}: {name}")

    def _on_analyzed(self, beat_id: int, result: dict) -> None:
        # Don't let an embedded cover overwrite artwork the user already set.
        existing = self.db.get_beat(beat_id)
        if existing is not None and existing["artwork_path"]:
            result.pop("artwork_path", None)
        self.db.update_beat(beat_id, **result)
        row = self.db.get_beat(beat_id)
        extra = []
        if result.get("bpm") is not None:
            extra.append(f"{result['bpm']:g} BPM")
        if result.get("key"):
            extra.append(result["key"])
        tail = f"  ({', '.join(extra)})" if extra else ""
        self.progress.log_line(f"✓ {row['filename'] if row else beat_id}{tail}")
        if row:
            core_manifest.refresh_for_beat(self.db, row["file_path"])
        self._refresh_row_or_table(beat_id)

    def _on_analysis_error(self, beat_id: int, message: str) -> None:
        self.db.update_beat(beat_id, analysis_status="error")
        row = self.db.get_beat(beat_id)
        self.progress.log_line(f"✗ {row['filename'] if row else beat_id}: {message}")
        self._refresh_row_or_table(beat_id)

    def _on_progress(self) -> None:
        self._analysis_done += 1
        self._update_progress_message()
        if self._analysis_done >= self._analysis_total:
            self._analysis_total = self._analysis_done = 0
            self.progress.end("Analysis complete")
            self.statusBar().showMessage("Analysis complete", 3000)
            self._update_duplicate_indicator()   # fingerprints now available

    def _cancel_analysis(self) -> None:
        """Stop queuing the rest of the analysis batch.

        pool.clear() drops runnables that haven't started; the few already
        running finish (their DB writes are real results, harmless to keep).
        Cancelled-but-unstarted beats stay analysis_status='pending', so they
        re-queue on the next launch/rescan — resume is free.

        ponytail: cancel stops the queue, not the current file — analysis is one
        opaque librosa call per file, not worth mid-call interruption plumbing.
        """
        self.pool.clear()
        self._analysis_total = self._analysis_done = 0
        self.progress.end("Analysis cancelled")

    def _update_progress_message(self) -> None:
        if self._analysis_total:
            self.progress.update(self._analysis_done, self._analysis_total)
            self.statusBar().showMessage(
                f"Analyzing {self._analysis_done}/{self._analysis_total}…"
            )

    def _refresh_row_or_table(self, beat_id: int) -> None:
        # Update only the affected row in place — rebuilding the whole table on
        # every per-file analysis completion is the main source of slowness.
        row = self.db.get_beat(beat_id)
        if row is not None:
            missing = importer.is_missing(row)
            status = "missing" if missing else (row["analysis_status"] or "")
            values = [
                self._title_text(row),
                "" if row["bpm"] is None else f"{row['bpm']:g}",
                row["key"] or "", row["genre"] or "", row["mood"] or "", status,
            ]
            for r in range(self.table.rowCount()):
                head = self.table.item(r, 0)
                if head and head.data(Qt.UserRole) == beat_id:
                    for col, val in enumerate(values):
                        cell = self.table.item(r, col)
                        if cell is not None:
                            cell.setText(str(val))
                    break
        if beat_id == self._selected_beat_id():
            self._on_selection()  # refresh detail panel's analysis line

    # -- selection / editing ----------------------------------------------

    def _selected_beat_id(self) -> Optional[int]:
        items = self.table.selectedItems()
        return items[0].data(Qt.UserRole) if items else None

    def _checked_beat_ids(self) -> list:
        ids = []
        for r in range(self.table.rowCount()):
            it = self.table.item(r, 0)
            if it is not None and it.checkState() == Qt.Checked:
                ids.append(it.data(Qt.UserRole))
        return ids

    def _selected_beat_ids(self) -> list:
        # Checked rows win; fall back to the highlighted selection when none are.
        checked = self._checked_beat_ids()
        if checked:
            return checked
        ids = []
        for item in self.table.selectedItems():
            bid = item.data(Qt.UserRole)
            if bid not in ids:
                ids.append(bid)
        return ids

    def _on_select_all_clicked(self) -> None:
        want = Qt.Checked if self._checked_beat_ids() != self._all_beat_ids() \
            else Qt.Unchecked
        self.table.blockSignals(True)
        for r in range(self.table.rowCount()):
            it = self.table.item(r, 0)
            if it is not None:
                it.setCheckState(want)
        self.table.blockSignals(False)
        self._sync_select_all()

    def _all_beat_ids(self) -> list:
        return [self.table.item(r, 0).data(Qt.UserRole)
                for r in range(self.table.rowCount())
                if self.table.item(r, 0) is not None]

    def _sync_select_all(self, item=None) -> None:
        if item is not None and item.column() != 0:
            return
        total = self.table.rowCount()
        checked = len(self._checked_beat_ids())
        self.select_all.blockSignals(True)
        if total == 0 or checked == 0:
            self.select_all.setCheckState(Qt.Unchecked)
        elif checked == total:
            self.select_all.setCheckState(Qt.Checked)
        else:
            self.select_all.setCheckState(Qt.PartiallyChecked)
        self.select_all.blockSignals(False)

    # -- edit state (green rows) + Save-to-JSON ----------------------------

    @staticmethod
    def _title_text(b) -> str:
        title = b["title"] or b["filename"]
        return f"🏷 {title}" if b["auto_tag"] else title

    def _row_for_beat(self, beat_id: int) -> int:
        for r in range(self.table.rowCount()):
            it = self.table.item(r, 0)
            if it is not None and it.data(Qt.UserRole) == beat_id:
                return r
        return -1

    def _mark_edited(self, beat_id) -> None:
        """Flag a beat as having unsaved edits → green row + enable Save."""
        if beat_id is None:
            return
        self._edited_ids.add(beat_id)
        r = self._row_for_beat(beat_id)
        if r >= 0:
            green = QColor(COLORS["edited"])
            for col in range(self.table.columnCount()):
                cell = self.table.item(r, col)
                if cell is not None:
                    cell.setBackground(green)
        self._update_save_button()

    def _update_save_button(self) -> None:
        self.btn_save_json.setEnabled(bool(self._edited_ids))

    def _save_changes_to_json(self) -> None:
        """Flush all pending edits to the per-folder beats.json files; clear green."""
        if not self._edited_ids:
            return
        written = 0
        for bid in list(self._edited_ids):
            row = self.db.get_beat(bid)
            if row and core_manifest.refresh_for_beat(self.db, row["file_path"]):
                written += 1
        self._edited_ids.clear()
        self._update_save_button()
        self.refresh_library(self.search.text())   # repaint without green
        self.statusBar().showMessage(f"Saved changes to {written} folder JSON file(s)", 3000)

    # -- right-click context menu ------------------------------------------

    def _table_context_menu(self, pos) -> None:
        item = self.table.itemAt(pos)
        if item is None:
            return
        clicked_id = item.data(Qt.UserRole)
        ids = self._selected_beat_ids()
        if clicked_id not in ids:        # right-click outside selection → that row
            ids = [clicked_id]
        rows = [self.db.get_beat(i) for i in ids]
        rows = [r for r in rows if r is not None]
        if not rows:
            return

        menu = QMenu(self)
        menu.addAction(f"Remove from library ({len(rows)})",
                       lambda: self._remove_beats(ids))
        all_marked = all(r["auto_tag"] for r in rows)
        if all_marked:
            menu.addAction("Unmark for Auto Tags",
                           lambda: self._set_auto_tag(ids, False))
        else:
            menu.addAction("Mark for Auto Tags",
                           lambda: self._set_auto_tag(ids, True))
        menu.exec(self.table.viewport().mapToGlobal(pos))

    def _set_auto_tag(self, ids: list, mark: bool) -> None:
        for bid in ids:
            self.db.update_beat(bid, auto_tag=1 if mark else 0)
            self._edited_ids.add(bid)
        self._update_save_button()
        self.refresh_library(self.search.text())
        verb = "Marked" if mark else "Unmarked"
        self.statusBar().showMessage(f"{verb} {len(ids)} beat(s) for auto tags", 2500)

    def _remove_beats(self, ids: list) -> None:
        """Remove beats from the library view (catalog only — files stay on disk)."""
        for bid in ids:
            self.db.delete_beat(bid)     # non-destructive: audio file untouched
            self._edited_ids.discard(bid)
        self._update_save_button()
        self.refresh_library(self.search.text())
        self.statusBar().showMessage(
            f"Removed {len(ids)} from library (files left on disk)", 3000)

    def _batch_rename(self) -> None:
        ids = self._selected_beat_ids()
        if not ids:  # nothing selected -> offer the whole filtered view
            ids = [b["id"] for b in self.db.list_beats(search=self.search.text() or None)]
        rows = [self.db.get_beat(i) for i in ids]
        rows = [r for r in rows if r is not None and not importer.is_missing(r)]
        if not rows:
            self.statusBar().showMessage(
                "No present beats selected to rename.", 3000)
            return
        dlg = BatchRenameDialog(self.db, rows, self)
        dlg.exec()
        if dlg.applied:
            self.refresh_library(self.search.text())
            self.statusBar().showMessage(f"Renamed {dlg.applied} file(s)", 4000)

    # -- batch operations -------------------------------------------------

    def _batch_targets(self) -> list:
        ids = self._selected_beat_ids()
        if not ids:
            self.statusBar().showMessage(
                "Select beats first (Ctrl/Shift-click in the library).", 3500)
        return ids

    def _batch_detect(self) -> None:
        ids = self._batch_targets()
        if not ids:
            return
        for bid in ids:
            self.db.update_beat(bid, analysis_status="pending")
        self.refresh_library(self.search.text())
        self.analyze_pending()   # reuses the analysis worker + progress

    def _batch_export_previews(self) -> None:
        ids = self._batch_targets()
        if not ids:
            return
        jobs = []
        for bid in ids:
            row = self.db.get_beat(bid)
            if row is None or importer.is_missing(row):
                continue
            placements = self._load_placements(row)
            if not placements:
                continue
            beat_name = self._beat_name(row)
            out = self._export_subdir("previews") / f"{beat_name}_tagged.mp3"
            art = row["artwork_path"]
            jobs.append({
                "name": row["filename"], "input": row["file_path"],
                "placements": placements, "layers": self._load_layers(row),
                "out": str(out), "cfg": TaggingConfig(producer=config.producer()),
                "cover": str(art) if art and Path(art).exists() else None,
                "tags": core_metadata.build_id3_tags(
                    config.producer(), title=row["title"] or beat_name,
                    genre=row["genre"], bpm=row["bpm"], key=row["key"],
                    mood=row["mood"], tags=self.db.get_tags(bid)),
            })
        if not jobs:
            self.statusBar().showMessage("No selected beats have placed tags.", 3500)
            return

        def fn(j):
            return pipeline.export_with_placements(
                j["input"], j["placements"], j["out"], j["cfg"],
                tags=j["tags"], cover=j["cover"], layers=j["layers"])

        self._run_batch(jobs, fn, "Exporting previews", self._export_subdir("previews"))

    def _batch_buyer_packages(self) -> None:
        ids = self._batch_targets()
        if not ids:
            return
        to_wav = config.convert_master_to_wav()
        jobs = []
        for bid in ids:
            row = self.db.get_beat(bid)
            if row is None or importer.is_missing(row):
                continue
            beat_name = self._beat_name(row)
            master = self._master_path(row)
            manifest = self._export_subdir("metadata") / f"{beat_name}.json"
            placements = self._load_placements(row)
            core_exports.update_manifest(str(manifest), {
                "beat_name": beat_name, "bpm": row["bpm"], "key": row["key"],
                "tag_times": sorted(round(p.position_sec, 3) for p in placements),
                "clean_master": os.path.relpath(
                    str(master), self._export_base()).replace("\\", "/"),
            })
            jobs.append({"name": row["filename"], "input": row["file_path"],
                         "master": str(master), "manifest": str(manifest),
                         "zip": str(self._export_subdir("buyer_packages") / f"{beat_name}.zip"),
                         "to_wav": to_wav})
        if not jobs:
            self.statusBar().showMessage("No present beats selected.", 3500)
            return

        def fn(j):
            core_exports.export_clean_master(j["input"], j["master"], to_wav=j["to_wav"])
            return core_exports.build_buyer_package(j["master"], j["manifest"], j["zip"])

        self._run_batch(jobs, fn, "Building packages", self._export_subdir("buyer_packages"))

    def _run_batch(self, jobs, fn, label, folder) -> None:
        if self._exporting:
            return
        self._set_exporting(True)
        self._batch_ok = self._batch_fail = 0
        self._batch_folder = str(folder)
        self.progress.begin(label, len(jobs))
        self.pool.start(BatchRunnable(jobs, fn, lambda j: j["name"], self.batch_signals))

    def _on_batch_progress(self, done: int, total: int, name: str) -> None:
        self.progress.update(done, total, f"{name}  ({done}/{total})")

    def _on_batch_result(self, ok: bool, name: str, detail: str) -> None:
        if ok:
            self._batch_ok += 1
            self.progress.log_line(f"✓ {name}")
        else:
            self._batch_fail += 1
            self.progress.log_line(f"✗ {name}: {detail}")
        self.progress.set_counts(self._batch_ok, self._batch_fail)

    def _on_batch_finished(self, ok: int, fail: int) -> None:
        self._set_exporting(False)
        self.progress.end(f"Batch complete — {ok} ok, {fail} failed",
                          folder=self._batch_folder)
        if self._batch_folder and Path(self._batch_folder).name == "previews":
            self._write_previews_manifest()

    def _write_previews_manifest(self) -> None:
        """Write/refresh previews.json listing only the generated tagged previews."""
        folder = self._export_subdir("previews")
        files = sorted(folder.glob("*_tagged.mp3"))
        data = {
            "count": len(files),
            "previews": [{"file": f.name, "size_bytes": f.stat().st_size,
                          "modified": int(f.stat().st_mtime)} for f in files],
        }
        try:
            (folder / "previews.json").write_text(
                json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        except OSError:  # ponytail: read-only export dir — skip
            pass

    def _create_session(self, row, stems: dict) -> None:
        """Auto-create a DAW Mode session when stems are generated."""
        from core import session as core_session
        try:
            bn = self._beat_name(row)
            path = core_session.session_path(str(self._export_base()), bn)
            if Path(path).exists():
                return
            placements = self._load_placements(row)
            core_session.save_session(path, core_session.build_session(
                bn, bpm=row["bpm"], key=row["key"], duration=row["duration_sec"],
                source_master=row["file_path"], stems=stems,
                tag_placements=[{"pos": p.position_sec, "tag": p.tag_path}
                                for p in placements]))
        except Exception:  # noqa: BLE001 - session is best-effort
            pass

    def _open_daw_mode(self) -> None:
        bid = self._current_beat_id
        if bid is None:
            self.statusBar().showMessage("Select a beat first.", 3000)
            return
        row = self.db.get_beat(bid)
        if not row or not row["stems"]:
            box = QMessageBox(self)
            box.setWindowTitle("DAW Mode")
            box.setText("This beat has no stems yet.")
            box.setInformativeText("Split it into stems first to open DAW Mode?")
            box.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
            if box.exec() == QMessageBox.Yes:
                self._split_stems(ids=[bid])
            return
        win = DawModeWindow(self.db, bid, self)
        self._daw_windows.append(win)
        win.show()

    # -- stem separation --------------------------------------------------

    def _split_stems(self, ids: Optional[list] = None) -> None:
        if ids is None:
            ids = self._selected_beat_ids()
            if not ids and self._current_beat_id:
                ids = [self._current_beat_id]
        if not ids:
            self.statusBar().showMessage("Select beats to split.", 3000)
            return
        if not self.stem_engine.available():
            self._prompt_install_demucs(lambda: self._run_stem_split(ids))
            return
        self._run_stem_split(ids)

    def _warm_stem_model(self) -> None:
        """Rebuild the engine for the chosen model and pre-download it in the
        background (or offer to install Demucs if it isn't present yet)."""
        model = config.demucs_model()
        self.stem_engine = core_stems.get_engine("Demucs", model)
        if not self.stem_engine.available():
            self._prompt_install_demucs(lambda: None)
            return
        self.progress.log_line(f"Downloading stem model '{model}' in the background…")
        sig = ExportSignals()
        sig.done.connect(lambda _p: self.progress.log_line(f"Stem model '{model}' ready."))
        sig.error.connect(lambda m: self.progress.log_line(f"Model download failed: {m}"))
        self._warm_signals = sig    # keep a ref so it isn't garbage-collected
        self.pool.start(FunctionExportRunnable(
            lambda: (self.stem_engine._load_model(), "")[1], sig))

    def _prompt_install_demucs(self, then) -> None:
        box = QMessageBox(self)
        box.setWindowTitle("Install stem separator")
        box.setText("Demucs (stem separation) isn't installed.")
        box.setInformativeText(
            "Install it now? This downloads PyTorch + Demucs (~2 GB) and may take "
            "several minutes. It runs in the background.")
        box.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
        if box.exec() != QMessageBox.Yes:
            return
        cmd = self.stem_engine.install_command()
        self._install_then = then
        self._set_exporting(True)
        self.progress.begin("Installing Demucs (downloading ~2 GB)", 1)
        self.pool.start(InstallRunnable(cmd, self.install_progress_signals))

    def _on_install_finished(self, ok: bool, message: str) -> None:
        self._set_exporting(False)
        if ok:
            self.progress.end("Demucs installed")
            then, self._install_then = self._install_then, None
            if then:
                then()
        else:
            self.progress.end("Install failed")
            QMessageBox.warning(self, "Install failed",
                                f"Could not install Demucs: {message}")
            self._install_then = None

    def _run_stem_split(self, ids: list) -> None:
        if self._exporting:
            return
        base = self._export_subdir("stems")
        jobs = []
        for bid in ids:
            row = self.db.get_beat(bid)
            if row is None or importer.is_missing(row):
                continue
            out_dir = str(base / self._beat_name(row))
            jobs.append((bid, row["file_path"], out_dir, row["filename"]))
        if not jobs:
            self.statusBar().showMessage("No present beats selected.", 3000)
            return
        self._stem_jobs = jobs
        self._stem_total = len(jobs)
        self._stem_done = self._stem_ok = self._stem_fail = 0
        self._set_exporting(True)
        self.progress.begin("Splitting stems", self._stem_total)
        self._start_next_stem()

    def _start_next_stem(self) -> None:
        if not self._stem_jobs:
            self._set_exporting(False)
            self.progress.end(
                f"Stems: {self._stem_ok} ok, {self._stem_fail} failed",
                folder=str(self._export_subdir("stems")))
            return
        bid, inp, out_dir, name = self._stem_jobs.pop(0)
        self.progress.update(
            self._stem_done, self._stem_total,
            f"Splitting stems {self._stem_done + 1} of {self._stem_total}: {name}")
        self.pool.start(StemRunnable(bid, inp, out_dir, self.stem_engine, self.stem_signals))

    def _on_stem_done(self, beat_id: int, stems: dict) -> None:
        self.db.update_beat(beat_id, stems=json.dumps(stems))
        row = self.db.get_beat(beat_id)
        self._create_session(row, stems)
        self._stem_ok += 1
        self._stem_done += 1
        self.progress.log_line(f"✓ {row['filename'] if row else beat_id}: "
                               f"{len(stems)} stems")
        self.progress.set_counts(self._stem_ok, self._stem_fail)
        self._start_next_stem()

    def _on_stem_error(self, beat_id: int, message: str) -> None:
        self._stem_fail += 1
        self._stem_done += 1
        self.progress.log_line(f"✗ stem split: {message}")
        self.progress.set_counts(self._stem_ok, self._stem_fail)
        self._start_next_stem()

    def _find_duplicates(self) -> None:
        items = [(b["id"], b["fingerprint"]) for b in self.db.list_beats()
                 if b["fingerprint"] and not b["ignored"]]
        groups_ids = core_fingerprint.group_duplicates(items)
        if not groups_ids:
            self.statusBar().showMessage(
                "No duplicates found (beats must be analyzed first).", 4000)
            return
        groups = [[self.db.get_beat(i) for i in g] for g in groups_ids]
        dlg = DuplicatesDialog(self.db, groups, self)
        dlg.exec()
        if dlg.removed or dlg.ignored:
            self.refresh_library(self.search.text())
            self._update_duplicate_indicator()
            self.statusBar().showMessage(
                f"Removed {dlg.removed}, ignored {dlg.ignored} duplicate(s)", 4000)

    def _on_selection(self) -> None:
        bid = self._selected_beat_id()
        if bid is None:
            self.detail.clear()
            return
        row = self.db.get_beat(bid)
        if row is None:
            return
        self.detail.set_autocomplete(
            self.db.distinct_values("genre"),
            self.db.distinct_values("subgenre"),
            self.db.distinct_values("mood"),
            self.db.all_tag_names(),
        )
        missing = importer.is_missing(row)
        self.detail.load_beat(row, self.db.get_tags(bid), missing=missing)
        self.now_playing.setText(row["title"] or row["filename"])
        self._load_into_player(row, missing)

    # -- playback ----------------------------------------------------------

    def _load_into_player(self, row, missing: bool) -> None:
        # New beat -> load its saved tag placements (persisted per beat).
        self._current_path = row["file_path"]
        self._current_beat_id = row["id"]
        recovery.note_open(str(self._export_base()), row["id"])
        self._beat_duration_sec = row["duration_sec"] or 0.0
        self._beat_bpm = row["bpm"]
        self._update_stretch_display()
        self._placements = self._load_placements(row)
        self._layers = self._load_layers(row)
        self._fired_tags = set()
        self._last_pos_sec = 0.0
        self._refresh_markers()

        # Waveform peaks (if analyzed)
        self.waveform.set_position(0.0)
        path = row["waveform_path"]
        if path and Path(path).exists():
            try:
                self.waveform.set_peaks(wf.load_peaks(path))
            except Exception:  # noqa: BLE001 - bad cache shouldn't break selection
                self.waveform.clear()
        else:
            self.waveform.clear()

        # Structure section dividers + detected drop/hook (if analyzed)
        dur = self._beat_duration_sec or 0.0
        sections = self._load_json_list(row["structure"]) if dur else []
        self.waveform.set_sections([t / dur for t in sections] if dur else [])

        self._drop_sec = row["drop_sec"]
        self._hook_start = row["hook_start"]
        self.waveform.set_drop((self._drop_sec / dur) if (self._drop_sec and dur) else None)
        hs, he = row["hook_start"], row["hook_end"]
        self.waveform.set_hook(
            (hs / dur, he / dur) if (hs is not None and he is not None and dur) else None)

        # Audio source
        playable = (not missing) and self.player.available
        if not missing:
            self.player.load(row["file_path"])
        else:
            self.player.stop()
        self.btn_play.setEnabled(playable)
        self.seek.setEnabled(playable)
        self.btn_play.setText("Play")

    def _on_duration(self, ms: int) -> None:
        self._duration_ms = ms
        self.seek.setRange(0, ms)
        self._update_time(0)

    def _on_position(self, ms: int) -> None:
        if not self.seek.isSliderDown():
            self.seek.blockSignals(True)
            self.seek.setValue(ms)
            self.seek.blockSignals(False)
        frac = (ms / self._duration_ms) if self._duration_ms else 0.0
        self.waveform.set_position(frac)
        self._update_time(ms)
        self._monitor_live_tags(ms / 1000.0)

    def _monitor_live_tags(self, pos_sec: float) -> None:
        """Fire each placed tag (ducking the beat) as the playhead reaches it."""
        delta = pos_sec - self._last_pos_sec
        # Seek / loop / big jump: re-sync without firing past tags.
        if delta < -0.2 or delta > 1.0:
            self._fired_tags = {i for i, p in enumerate(self._placements)
                               if p.position_sec <= pos_sec}
            self._last_pos_sec = pos_sec
            return
        for i, p in enumerate(self._placements):
            if i not in self._fired_tags and self._last_pos_sec < p.position_sec <= pos_sec:
                self._fired_tags.add(i)
                if self._layer_active(p.tag_path):   # respect mute/solo/enable
                    self._audition_stretched(p.tag_path, p.stretch_ratio,
                                             p.preserve_pitch, self._layer_volume(p.tag_path))
        self._last_pos_sec = pos_sec

    def _seek_fraction(self, fraction: float) -> None:
        if self._duration_ms:
            self.player.set_position(int(fraction * self._duration_ms))

    def _update_time(self, ms: int) -> None:
        self.time_label.setText(f"{self._fmt(ms)} / {self._fmt(self._duration_ms)}")

    @staticmethod
    def _fmt(ms: int) -> str:
        s = int(ms // 1000)
        return f"{s // 60}:{s % 60:02d}"

    # -- tagging (Phase 5) -------------------------------------------------

    def _on_active_tag(self, path: str) -> None:
        self._active_tag = path or None

    def _on_row_double_clicked(self, _item) -> None:
        # Double-clicking a song starts playback (selection already loaded it).
        if self.btn_play.isEnabled():
            self.player.play()

    def _preview_active_tag(self) -> None:
        if self._active_tag:
            self.player.play_tag(self._active_tag)
        else:
            self.statusBar().showMessage("Select a tag to preview.", 2000)

    def _on_place_mode(self, on: bool) -> None:
        self.waveform.set_mode("place" if on else "seek")
        hint = ("Click the waveform to place the tag · drag a marker to move it · "
                "click a marker to remove it." if on else "Ready")
        self.statusBar().showMessage(hint)

    def _on_crop_mode(self, on: bool) -> None:
        if on:
            self.waveform.set_mode("crop")
            self.statusBar().showMessage(
                "Drag across the waveform to select the preview region.")
        else:
            self.waveform.clear_crop()
            self.waveform.set_mode("place" if self.tag_panel.place_mode() else "seek")
            self.statusBar().showMessage("Ready")

    # -- tempo-aware stretch ----------------------------------------------

    def _compute_stretch(self) -> tuple:
        """(ratio, preserve_pitch) for the active tag against the current beat."""
        s = self.tag_panel.stretch_settings()
        pp = s["preserve_pitch"]
        if not s["match"]:
            return 1.0, pp
        if s["mode"] == "manual":
            return s["manual_ratio"], pp
        res = core_stretch.compute(self._beat_bpm, s["native_bpm"], s["mode"])
        return res["ratio"], pp

    def _update_stretch_display(self) -> None:
        s = self.tag_panel.stretch_settings()
        if not s["match"]:
            self.tag_panel.set_stretch_display("Stretch: off")
            return
        if s["mode"] == "manual":
            self.tag_panel.set_stretch_display(f"Stretch: {s['manual_ratio']:.2f}× (manual)")
            return
        if not self._beat_bpm or not s["native_bpm"]:
            self.tag_panel.set_stretch_display("Stretch: set Tag BPM + analyze beat")
            return
        res = core_stretch.compute(self._beat_bpm, s["native_bpm"], s["mode"])
        if abs(res["ratio"] - 1.0) < core_stretch.NOOP_TOLERANCE:
            self.tag_panel.set_stretch_display("Stretch: 1.00× (no change)")
            return
        txt = f"Stretch: {res['ratio']:.2f}×"
        if not res["in_limits"]:
            txt += "  ⚠ out of range"
            if res["suggestion"]:
                txt += f" — try {res['suggestion']}-time"
        self.tag_panel.set_stretch_display(txt)

    def _stretch_key(self, tag_path: str, ratio: float, pp: bool) -> tuple:
        return (tag_path, round(ratio, 4), bool(pp))

    def _render_stretch(self, tag_path: str, ratio: float, pp: bool) -> str:
        """Render a stretched tag to a cached temp wav. Runs off the UI thread
        (the librosa phase vocoder is too slow to block on). Returns the path."""
        key = self._stretch_key(tag_path, ratio, pp)
        cached = self._stretch_cache.get(key)
        if cached and Path(cached).exists():
            return cached
        import hashlib
        import tempfile

        from core import audio as core_audio
        seg = core_stretch.stretch_segment(core_audio.load_audio(tag_path), ratio, pp)
        h = hashlib.md5(repr(key).encode()).hexdigest()[:10]
        tmp = str(Path(tempfile.gettempdir()) / f"ph_tag_{h}.wav")
        seg.export(tmp, format="wav")
        self._stretch_cache[key] = tmp   # ponytail: GIL-atomic; add a lock if renders ever run concurrently
        return tmp

    def _audition_stretched(self, tag_path: str, ratio: float, pp: bool,
                            volume: float = 1.0) -> None:
        """Play a tag at the given stretch. No stretch / already-rendered plays
        instantly; otherwise render off the UI thread and play when ready so the
        transport never freezes."""
        if not tag_path:
            return
        if not ratio or abs(ratio - 1.0) < core_stretch.NOOP_TOLERANCE:
            self.player.play_tag(tag_path, volume)   # imperceptible stretch -> play raw
            return
        cached = self._stretch_cache.get(self._stretch_key(tag_path, ratio, pp))
        if cached and Path(cached).exists():
            self.player.play_tag(cached, volume)
            return
        self._pending_audition_volume = volume
        self.statusBar().showMessage("Rendering stretched preview…")
        self.pool.start(FunctionExportRunnable(
            lambda: self._render_stretch(tag_path, ratio, pp), self.audition_signals))

    def _on_audition_ready(self, path: str) -> None:
        self.statusBar().clearMessage()
        if path:
            self.player.play_tag(path, self._pending_audition_volume)

    def _preview_stretch(self) -> None:
        if not self._active_tag:
            self.statusBar().showMessage("Select a tag to preview.", 2000)
            return
        ratio, pp = self._compute_stretch()
        self._audition_stretched(self._active_tag, ratio, pp,
                                 self._layer_volume(self._active_tag))

    def _open_stretch_editor(self) -> None:
        if not self._placements:
            self.statusBar().showMessage("No placed tags to edit.", 2500)
            return
        dlg = StretchEditorDialog(self._placements, self)
        if not dlg.exec():
            return
        self._placements = [
            Placement(p.position_sec, p.tag_path, ratio, pp)
            for p, (ratio, pp) in zip(self._placements, dlg.results())]
        self._refresh_markers(save=True)
        self.statusBar().showMessage("Stretch updated.", 2000)

    def _place_tag_at_fraction(self, fraction: float) -> None:
        if not (self._active_tag and self._beat_duration_sec > 0):
            self.statusBar().showMessage("Select a tag in the tag library first.", 3000)
            return
        pos = round(fraction * self._beat_duration_sec, 3)
        ratio, pp = self._compute_stretch()
        self._placements.append(Placement(pos, self._active_tag, ratio, pp))
        self._placements.sort(key=lambda p: p.position_sec)
        self._refresh_markers(save=True)
        if self._layer_active(self._active_tag):  # instant audition on placement
            self._audition_stretched(self._active_tag, ratio, pp,
                                     self._layer_volume(self._active_tag))

    def _remove_marker(self, index: int) -> None:
        if 0 <= index < len(self._placements):
            del self._placements[index]
            self._refresh_markers(save=True)

    def _move_marker(self, index: int, fraction: float) -> None:
        if 0 <= index < len(self._placements) and self._beat_duration_sec > 0:
            pos = round(fraction * self._beat_duration_sec, 3)
            old = self._placements[index]
            self._placements[index] = Placement(
                pos, old.tag_path, old.stretch_ratio, old.preserve_pitch)
            self._placements.sort(key=lambda p: p.position_sec)
            self._refresh_markers(save=True)

    # -- placement persistence --------------------------------------------

    def _load_placements(self, row) -> list:
        raw = row["placements"]
        if not raw:
            return []
        try:
            data = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            return []
        return [Placement(float(d["pos"]), d["tag"],
                          float(d.get("ratio", 1.0)), bool(d.get("pp", True)))
                for d in data if "pos" in d and "tag" in d]

    @staticmethod
    def _load_json_list(raw) -> list:
        if not raw:
            return []
        try:
            data = json.loads(raw)
            return data if isinstance(data, list) else []
        except (json.JSONDecodeError, TypeError):
            return []

    def _load_layers(self, row) -> dict:
        raw = row["layers"]
        if not raw:
            return {}
        try:
            data = json.loads(raw)
            return data if isinstance(data, dict) else {}
        except (json.JSONDecodeError, TypeError):
            return {}

    @staticmethod
    def _dump_placements(placements) -> list:
        """Serialize placements to JSON-ready dicts (stretch only when non-trivial)."""
        out = []
        for p in placements:
            d = {"pos": p.position_sec, "tag": p.tag_path}
            if abs(p.stretch_ratio - 1.0) >= core_stretch.NOOP_TOLERANCE:
                d["ratio"] = round(p.stretch_ratio, 4)
                d["pp"] = p.preserve_pitch
            out.append(d)
        return out

    def _stretch_map(self) -> dict:
        """tag path -> stored native BPM, for tempo-matching rotated tags."""
        return {r["path"]: r["native_bpm"] for r in self.db.list_tag_files()}

    def _apply_stretch(self, placements, beat_bpm, nbpm_map=None) -> list:
        """Stamp the current tempo-match settings onto a list of placements."""
        s = self.tag_panel.stretch_settings()
        if not s["match"]:
            return list(placements)
        nbpm_map = self._stretch_map() if nbpm_map is None else nbpm_map
        pp = s["preserve_pitch"]
        out = []
        for p in placements:
            if s["mode"] == "manual":
                ratio = s["manual_ratio"]
            else:
                ratio = core_stretch.compute(
                    beat_bpm, nbpm_map.get(p.tag_path), s["mode"])["ratio"]
            out.append(Placement(p.position_sec, p.tag_path, ratio, pp))
        return out

    def _save_placements(self) -> None:
        if self._current_beat_id is None:
            return
        self.db.update_beat(
            self._current_beat_id,
            placements=json.dumps(self._dump_placements(self._placements)),
            layers=json.dumps(self._layers))
        self._mark_edited(self._current_beat_id)

    def _on_crop_changed(self, start: float, end: float) -> None:
        if self._beat_duration_sec > 0:
            length = (end - start) * self._beat_duration_sec
            self.statusBar().showMessage(f"Preview region: {self._fmt(int(length*1000))}")

    def _refresh_markers(self, save: bool = False) -> None:
        dur = self._beat_duration_sec or 0.0
        fractions = [p.position_sec / dur for p in self._placements] if dur else []
        self.waveform.set_markers(fractions)
        self.tag_panel.set_placement_count(len(self._placements))
        self._sync_layers()
        if save:
            self._save_placements()

    def _sync_layers(self) -> None:
        """Ensure each placed tag has a layer (keep existing props; drop unused)."""
        placed = []
        for p in self._placements:
            if p.tag_path not in placed:
                placed.append(p.tag_path)
        self._layers = {t: self._layers.get(t, core_layers.default_layer()) for t in placed}
        self.layers_panel.set_layers(self._layers)

    def _on_layer_changed(self, tag_path: str, props: dict) -> None:
        self._layers[tag_path] = props
        self._save_placements()

    def _layer_active(self, tag_path: str) -> bool:
        if not self._layers:
            return True
        return tag_path in core_layers.active_tag_paths(self._layers)

    def _layer_volume(self, tag_path: str) -> float:
        layer = self._layers.get(tag_path)
        if not layer:
            return 1.0
        return 10 ** (float(layer.get("volume_db", 0.0)) / 20.0)

    def _beat_context(self, row):
        """(structure, drop, hook) for a beat row, for auto-placement."""
        structure = self._load_json_list(row["structure"]) if row else []
        drop = row["drop_sec"] if row else None
        hook = ((row["hook_start"], row["hook_end"])
                if row and row["hook_start"] is not None else None)
        return structure, drop, hook

    def _on_autoplace(self) -> None:
        tags = self.tag_panel.all_tag_paths()
        if not tags:
            self.statusBar().showMessage("No enabled tags in the library.", 3000)
            return
        selected = self._selected_beat_ids()
        if len(selected) <= 1 and self._beat_duration_sec <= 0:
            self.statusBar().showMessage("Analyze the beat first (no duration yet).", 3000)
            return

        row = self.db.get_beat(self._current_beat_id) if self._current_beat_id else None
        structure, drop, hook = self._beat_context(row)
        dlg = AutoPlaceDialog(tags, self._beat_duration_sec, structure, drop, hook,
                              len(selected), self)
        if not dlg.exec():
            return

        if len(selected) > 1:
            self._batch_autoplace(dlg, selected)
        else:
            self._placements = self._apply_stretch(
                dlg.compute_for(self._beat_duration_sec, structure, drop, hook),
                self._beat_bpm)
            self._refresh_markers(save=True)

    def _batch_autoplace(self, dlg, beat_ids: list) -> None:
        self.progress.begin("Auto-placing", len(beat_ids))
        nbpm_map = self._stretch_map()
        done = applied = 0
        for bid in beat_ids:
            row = self.db.get_beat(bid)
            done += 1
            if row is None or not row["duration_sec"]:
                self.progress.log_line(
                    f"✗ {row['filename'] if row else bid}: not analyzed")
            else:
                structure, drop, hook = self._beat_context(row)
                placements = self._apply_stretch(
                    dlg.compute_for(row["duration_sec"], structure, drop, hook),
                    row["bpm"], nbpm_map)
                self.db.update_beat(bid, placements=json.dumps(
                    self._dump_placements(placements)))
                applied += 1
                self.progress.log_line(f"✓ {row['filename']}: {len(placements)} tags")
            self.progress.update(done, len(beat_ids),
                                 f"Auto-placing {done} of {len(beat_ids)}")
        self.progress.end(f"Auto-placed {applied} beat(s)")
        self._on_selection()   # reload the current beat's (possibly updated) markers

    def _batch_tag(self) -> None:
        """Place tags at up to 4 manual times across the checked/selected beats."""
        tags = self.tag_panel.all_tag_paths()
        if not tags:
            self.statusBar().showMessage("No enabled tags in the library.", 3000)
            return
        ids = self._selected_beat_ids()
        if not ids:  # nothing selected -> offer the whole filtered view
            ids = [b["id"] for b in self.db.list_beats(search=self.search.text() or None)]
        if not ids:
            self.statusBar().showMessage("No beats to tag.", 3000)
            return

        dlg = BatchTagDialog(len(ids), self)
        if not dlg.exec():
            return
        times = dlg.times()

        self.progress.begin("Batch tagging", len(ids))
        nbpm_map = self._stretch_map()
        done = applied = 0
        for bid in ids:
            row = self.db.get_beat(bid)
            done += 1
            if row is None or not row["duration_sec"]:
                self.progress.log_line(
                    f"✗ {row['filename'] if row else bid}: not analyzed")
            else:
                # min_spacing=0: honor the exact times the user typed.
                placements = self._apply_stretch(
                    core_autoplace.suggest_placements(
                        "fixed_times", row["duration_sec"], tags, times=times,
                        min_spacing=0),
                    row["bpm"], nbpm_map)
                self.db.update_beat(bid, placements=json.dumps(
                    self._dump_placements(placements)))
                applied += 1
                self.progress.log_line(f"✓ {row['filename']}: {len(placements)} tags")
            self.progress.update(done, len(ids),
                                 f"Batch tagging {done} of {len(ids)}")
        self.progress.end(f"Tagged {applied} beat(s)")
        self._on_selection()   # reload the current beat's (possibly updated) markers

    def _tag_at_drop(self) -> None:
        if self._drop_sec and self._beat_duration_sec > 0:
            self._place_tag_at_fraction(self._drop_sec / self._beat_duration_sec)
        else:
            self.statusBar().showMessage("No drop detected for this beat.", 3000)

    def _tag_at_hook(self) -> None:
        if self._hook_start is not None and self._beat_duration_sec > 0:
            self._place_tag_at_fraction(self._hook_start / self._beat_duration_sec)
        else:
            self.statusBar().showMessage("No hook detected for this beat.", 3000)

    def _on_clear_tags(self) -> None:
        self._placements = []
        self._refresh_markers(save=True)

    def _batch_clear_tags(self) -> None:
        """Remove all placed tags + layer mixes from the checked/selected beats."""
        ids = self._selected_beat_ids()
        if not ids:  # nothing selected -> offer the whole filtered view
            ids = [b["id"] for b in self.db.list_beats(search=self.search.text() or None)]
        if not ids:
            self.statusBar().showMessage("No beats to clear.", 3000)
            return
        resp = QMessageBox.question(
            self, "Clear all tags",
            f"Remove all placed tags from {len(ids)} beat(s)?\n\n"
            f"This clears tag placements and layer mixes. Audio files and "
            f"metadata are untouched.",
            QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel)
        if resp != QMessageBox.Yes:
            return
        for bid in ids:
            self.db.update_beat(bid, placements="[]", layers="{}")
        self.statusBar().showMessage(f"Cleared tags from {len(ids)} beat(s)", 3000)
        self._on_selection()   # reload the current beat's (now empty) markers

    # -- non-destructive export workflow ----------------------------------
    #
    # The cataloged file is the clean master and is never modified. Previews are
    # rendered from clean source + tag layer; the tag stem is silence + tags. The
    # buyer package ships the clean master + manifest, never a de-tagged file.

    def _export_base(self) -> Path:
        base = Path(self.db.path).resolve().parent if self.db.path != ":memory:" else Path.cwd()
        return base

    def _startup_safety(self) -> None:
        base = str(self._export_base())
        try:
            self.db.backup(str(self._export_base() / "backups"))
        except Exception:  # noqa: BLE001 - backups are best-effort
            pass
        if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
            return
        bid = recovery.pending(base)
        if bid and self.db.get_beat(bid):
            if QMessageBox.question(self, APP_NAME,
                                    "A recovery session was found. Restore it?") \
                    == QMessageBox.Yes:
                self._select_beat_by_id(bid)
            else:
                recovery.mark_clean(base)

    def _select_beat_by_id(self, beat_id: int) -> None:
        for r in range(self.table.rowCount()):
            item = self.table.item(r, 0)
            if item and item.data(Qt.UserRole) == beat_id:
                self.table.selectRow(r)
                return

    def _show_about(self) -> None:
        repo = "https://github.com/papioshu/paperhands-beat-tools"
        QMessageBox.about(
            self, f"About {APP_NAME}",
            f"<h3>{APP_NAME}</h3>"
            f"<p>Version {__version__}</p>"
            f"<p>A beat catalog, tagger, stem splitter, and packager for producers.</p>"
            f"<p>Website &amp; GitHub: <a href='{repo}'>{repo}</a><br>"
            f"Support: <a href='{repo}/issues'>open an issue</a></p>"
            f"<p>Tags overlay your own audio only. Your masters are never modified.</p>")

    def _export_subdir(self, name: str) -> Path:
        d = self._export_base() / name
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _beat_name(self, row) -> str:
        return core_naming.build_output_stem(
            Path(row["filename"]).stem, row["bpm"], row["key"], suffix="")

    def _export_row(self):
        """Validate selection/readiness; return the beat row or None (with message)."""
        if self._exporting:
            return None
        if not self._current_path:
            self.statusBar().showMessage("Select a beat first.", 3000)
            return None
        row = self.db.get_beat(self._current_beat_id) if self._current_beat_id else None
        if row is None:
            return None
        if importer.is_missing(row):
            self.statusBar().showMessage("The clean master is missing — relocate it.", 3000)
            return None
        return row

    def _update_manifest(self, row, **paths) -> None:
        base = self._export_base()
        manifest = self._export_subdir("metadata") / f"{self._beat_name(row)}.json"
        rel = {k: os.path.relpath(v, base).replace("\\", "/")
               for k, v in paths.items() if v}
        core_exports.update_manifest(str(manifest), {
            "beat_name": self._beat_name(row),
            "tag_times": sorted(round(p.position_sec, 3) for p in self._placements),
            "bpm": row["bpm"],
            "key": row["key"],
            **rel,
        })

    def _start_export(self, fn, label: str) -> None:
        self._set_exporting(True)
        self.progress.begin(f"Exporting {label}", 1)
        self.statusBar().showMessage(f"Exporting {label}…")
        self.pool.start(FunctionExportRunnable(fn, self.export_signals))

    def _export_tagged_preview(self) -> None:
        row = self._export_row()
        if row is None:
            return
        if not self._placements:
            self.statusBar().showMessage("Place at least one tag first.", 3000)
            return
        crop = self.waveform.crop_seconds(self._beat_duration_sec)
        out_path = self._export_subdir("previews") / f"{self._beat_name(row)}_tagged.mp3"
        tags = core_metadata.build_id3_tags(
            config.producer(), title=row["title"] or Path(row["filename"]).stem,
            genre=row["genre"], bpm=row["bpm"], key=row["key"], mood=row["mood"],
            tags=self.db.get_tags(row["id"]),
        )
        cfg = TaggingConfig(producer=config.producer())
        placements = list(self._placements)
        src = self._current_path
        art = row["artwork_path"]
        cover = str(art) if art and Path(art).exists() else None
        layers = dict(self._layers)

        def work():
            pipeline.export_with_placements(
                src, placements, str(out_path), cfg, crop=crop, tags=tags,
                cover=cover, layers=layers)
            return str(out_path)

        self._update_manifest(row, tagged_preview=str(out_path))
        self._start_export(work, "tagged preview")

    def _master_path(self, row) -> Path:
        to_wav = config.convert_master_to_wav()
        ext = ".wav" if to_wav else (Path(row["filename"]).suffix or ".wav")
        return self._export_subdir("masters") / f"{self._beat_name(row)}_clean{ext}"

    def _export_clean_master(self) -> None:
        row = self._export_row()
        if row is None:
            return
        out_path = self._master_path(row)
        src = self._current_path
        to_wav = config.convert_master_to_wav()
        self._update_manifest(row, clean_master=str(out_path))
        self._start_export(
            lambda: core_exports.export_clean_master(src, str(out_path), to_wav=to_wav),
            "clean master")

    def _export_tag_stem(self) -> None:
        row = self._export_row()
        if row is None:
            return
        if not self._placements:
            self.statusBar().showMessage("Place at least one tag first.", 3000)
            return
        out_path = self._export_subdir("tag_stems") / f"{self._beat_name(row)}_tagonly.wav"
        placements = list(self._placements)
        src = self._current_path
        self._update_manifest(row, tag_stem=str(out_path))
        self._start_export(
            lambda: core_exports.export_tag_stem(src, placements, str(out_path)),
            "tag stem")

    def _export_buyer_package(self) -> None:
        row = self._export_row()
        if row is None:
            return
        beat_name = self._beat_name(row)
        master_path = self._master_path(row)
        manifest_path = self._export_subdir("metadata") / f"{beat_name}.json"
        zip_path = self._export_subdir("buyer_packages") / f"{beat_name}.zip"
        src = self._current_path
        to_wav = config.convert_master_to_wav()
        # Ensure the clean master + manifest exist before zipping.
        self._update_manifest(row, clean_master=str(master_path))

        def work():
            core_exports.export_clean_master(src, str(master_path), to_wav=to_wav)
            return core_exports.build_buyer_package(
                str(master_path), str(manifest_path), str(zip_path))

        self._start_export(work, "buyer package")

    def _set_exporting(self, on: bool) -> None:
        self._exporting = on
        self.tag_panel.set_export_enabled(not on)

    def _on_export_done(self, out_path: str) -> None:
        self._set_exporting(False)
        self.progress.update(1, 1)
        self.progress.log_line(f"✓ Exported → {Path(out_path).name}")
        self.progress.end("Export complete", folder=str(Path(out_path).parent))
        self.statusBar().showMessage(f"Exported → {Path(out_path).name}", 5000)
        if Path(out_path).parent.name == "previews":
            self._write_previews_manifest()

    def _on_export_error(self, message: str) -> None:
        self._set_exporting(False)
        self.progress.log_line(f"✗ Export failed: {message}")
        self.progress.end("Export failed")
        QMessageBox.warning(self, "Export failed", message)
        self.statusBar().showMessage("Export failed", 3000)

    def _on_save(self, beat_id: int, fields: dict, tag_names: list) -> None:
        self.db.update_beat(beat_id, **fields)
        self.db.set_tags(beat_id, tag_names)
        self._mark_edited(beat_id)   # JSON mirror flushed via the Save button
        self.refresh_library(self.search.text())
        self.statusBar().showMessage("Saved to library — use 💾 to write JSON", 2500)

    def _on_rename(self, beat_id: int) -> None:
        row = self.db.get_beat(beat_id)
        if row is None:
            return
        pattern, ok = QInputDialog.getText(
            self, "Rename file", "Filename pattern:", text=renamer.DEFAULT_PATTERN
        )
        if not ok or not pattern.strip():
            return
        from pathlib import Path
        new_stem = renamer.build_basename(
            pattern,
            title=row["title"] or row["filename"],
            original_stem=Path(row["filename"]).stem,
            bpm=row["bpm"],
            key=row["key"],
        )
        try:
            renamer.rename_in_place(self.db, beat_id, new_stem)
        except FileExistsError:
            QMessageBox.warning(self, "Rename", "A file with that name already exists.")
            return
        except FileNotFoundError:
            QMessageBox.warning(self, "Rename", "The original file is missing.")
            return
        self.refresh_library(self.search.text())
        self.statusBar().showMessage(f"Renamed to {new_stem}", 3000)

    def _set_artwork(self, beat_id: int) -> None:
        row = self.db.get_beat(beat_id)
        if row is None:
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "Choose artwork image (your own)", "",
            "Images (*.png *.jpg *.jpeg *.webp *.bmp)")
        if not path:
            return
        ext = Path(path).suffix or ".png"
        dst = self._export_subdir("artwork") / f"{self._beat_name(row)}{ext}"
        try:
            core_artwork.import_artwork(path, str(dst))
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "Artwork", str(exc))
            return
        self.db.update_beat(beat_id, artwork_path=str(dst))
        if beat_id == self._selected_beat_id():
            self.detail.set_artwork_thumb(str(dst))
        self.statusBar().showMessage("Artwork set", 2000)

    def _generate_artwork(self, beat_id: int) -> None:
        row = self.db.get_beat(beat_id)
        if row is None:
            return
        dst = self._export_subdir("artwork") / f"{self._beat_name(row)}.png"
        try:
            core_artwork.generate_artwork(
                str(dst), title=row["title"] or Path(row["filename"]).stem,
                bpm=row["bpm"], key=row["key"], mood=row["mood"])
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "Artwork", str(exc))
            return
        self.db.update_beat(beat_id, artwork_path=str(dst))
        if beat_id == self._selected_beat_id():
            self.detail.set_artwork_thumb(str(dst))
        self.statusBar().showMessage("Artwork generated", 2000)

    def _on_relocate(self, beat_id: int) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Locate the moved file", "",
            "Audio (*.mp3 *.wav *.aiff *.flac *.ogg *.m4a)"
        )
        if not path:
            return
        from pathlib import Path
        p = Path(path)
        self.db.update_beat(beat_id, file_path=str(p.resolve()), filename=p.name)
        self.refresh_library(self.search.text())
        self.statusBar().showMessage("Relocated", 2000)

    # -- import / scan / settings -----------------------------------------

    def _import_files(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Import beats", "",
            "Audio (*.mp3 *.wav *.aiff *.flac *.ogg *.m4a)"
        )
        if not paths:
            return
        self.progress.begin("Importing", 1)
        added = importer.import_paths(self.db, paths)
        self.progress.log_line(
            f"Imported {added} new beat(s) from {len(paths)} selected file(s)")
        self.progress.end(f"Imported {added} beat(s)")
        self.refresh_library(self.search.text())
        self.statusBar().showMessage(f"Imported {added} new beat(s)", 3000)
        self.analyze_pending()

    def _scan_folder(self) -> None:
        # ponytail: native dir picker can't host a checkbox, so use the non-native
        # QFileDialog and drop a checkbox into its grid layout.
        dlg = QFileDialog(self, "Scan a folder for beats")
        dlg.setFileMode(QFileDialog.Directory)
        dlg.setOption(QFileDialog.ShowDirsOnly, True)
        dlg.setOption(QFileDialog.DontUseNativeDialog, True)
        subdirs = QCheckBox("Include subfolders")
        subdirs.setChecked(True)
        dlg.layout().addWidget(subdirs, dlg.layout().rowCount(), 0, 1, -1)
        if dlg.exec() != QFileDialog.Accepted or not dlg.selectedFiles():
            return
        folder = dlg.selectedFiles()[0]
        self.progress.begin("Scanning", 1)
        added = importer.scan_folder(self.db, folder, recursive=subdirs.isChecked())
        self.progress.log_line(f"Scanned {folder}: {added} new beat(s)")
        self.progress.end(f"Scanned {added} beat(s)")
        self.refresh_library(self.search.text())
        self.statusBar().showMessage(f"Scanned: {added} new beat(s)", 3000)
        core_manifest.refresh_under(self.db, folder)   # write/refresh beats.json
        self.analyze_pending()

    def _open_settings(self) -> None:
        dlg = SettingsDialog(self.db, self)
        dlg.exec()
        if dlg.added_count or dlg.catalog_changed:
            self.refresh_library(self.search.text())
            self.analyze_pending()
            self._update_duplicate_indicator()
        if dlg.tags_changed:
            self.tag_panel.refresh_tags()
        if dlg.model_changed:
            self._warm_stem_model()
        if dlg.audio_changed:
            self.player.set_output_device(config.audio_output())
        if dlg.check_updates:
            self._manual_update_check = True
            self.update_checker.check_async(config.update_repo(), __version__)

    def _on_update_checked(self, available: bool, version: str, url: str, error: str) -> None:
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices

        if available and url:
            self.statusBar().showMessage(f"Update available: {version}", 8000)
            box = QMessageBox(self)
            box.setWindowTitle("Update available")
            box.setText(f"A new version ({version}) is available.")
            box.setInformativeText("Download and install it now?")
            btn_install = box.addButton("Download && Install", QMessageBox.AcceptRole)
            btn_page = box.addButton("Open page", QMessageBox.ActionRole)
            box.addButton("Later", QMessageBox.RejectRole)
            box.exec()
            clicked = box.clickedButton()
            if clicked is btn_install:
                self._download_and_install(config.update_repo())
            elif clicked is btn_page:
                QDesktopServices.openUrl(QUrl(url))
        elif self._manual_update_check:
            if error:
                QMessageBox.information(self, "Updates", f"Couldn't check: {error}")
            else:
                QMessageBox.information(self, "Updates",
                                        f"You're on the latest version ({__version__}).")
        self._manual_update_check = False

    def _download_and_install(self, repo: str) -> None:
        import tempfile

        dest = str(Path(tempfile.gettempdir()) / "PaperhandsBeatTools-setup.exe")
        self.progress.begin("Downloading update", 1)

        def work():
            url = updater.latest_installer_url(repo)
            if not url:
                raise RuntimeError("The latest release has no installer (.exe) asset.")
            return updater.download(url, dest)

        self.pool.start(FunctionExportRunnable(work, self.install_signals))

    def _on_installer_ready(self, path: str) -> None:
        self.progress.end("Downloaded — launching installer…")
        try:
            os.startfile(path)  # noqa: S606 - launch the trusted, just-downloaded installer
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "Update", f"Couldn't launch installer: {exc}")
            return
        from PySide6.QtWidgets import QApplication
        QApplication.instance().quit()   # close so the installer can replace files

    def _on_installer_error(self, message: str) -> None:
        self.progress.end("Update download failed")
        QMessageBox.warning(self, "Update", message)

    def closeEvent(self, event):  # noqa: N802 - Qt override
        recovery.mark_clean(str(self._export_base()))   # clean shutdown
        self.db.close()
        super().closeEvent(event)
