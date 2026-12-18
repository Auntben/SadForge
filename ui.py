"""
Main application window for SadForge.

The queue is a list of SceneEntry objects; table rows are rebuilt from it.
Background threads refer to entries by id, never by row number.
"""

import html
import os
import time
from dataclasses import dataclass, field

from PyQt6.QtCore import QItemSelectionModel, QStandardPaths, Qt, QTimer, QUrl
from PyQt6.QtGui import QBrush, QColor, QDesktopServices, QFont
from PyQt6.QtWidgets import (
    QApplication, QButtonGroup, QCheckBox, QComboBox, QFileDialog, QGroupBox,
    QHBoxLayout, QHeaderView, QLabel, QMainWindow, QMessageBox, QProgressBar,
    QPushButton, QRadioButton, QSizePolicy, QSpinBox, QSplitter, QStyle,
    QSystemTrayIcon, QToolButton, QTableWidget, QTableWidgetItem, QTextEdit, QVBoxLayout, QWidget,
)

import mover
import power
from harmony import find_installations
from settings import Settings, SettingsDialog
from version import __version__
from worker import (
    DONE, FAILED, STOPPED, MoveJob, MoveWorker, RenderJob, RenderResult,
    RenderWorker, ScanWorker,
)
from xstage import SceneInfo, display_path, foreign_folder, read_info

PENDING, IN_PROGRESS = 'pending', 'in_progress'

GREEN, RED, ORANGE, BLUE, GREY = '#4CAF50', '#F44336', '#FF9800', '#2196F3', '#9E9E9E'
YELLOW = '#FFC107'

_STATUS = {
    PENDING:     ('○  Pending',   GREY),
    IN_PROGRESS: ('◉  Rendering', BLUE),
    DONE:        ('✓  Done',      GREEN),
    FAILED:      ('✗  Failed',    RED),
    STOPPED:     ('■  Stopped',   ORANGE),
}

# Translucent, so the text stays readable in both light and dark mode.
_ROW_HIGHLIGHT = QBrush(QColor(33, 150, 243, 70))

COL_CHECK, COL_STATUS, COL_NAME, COL_VERSION, COL_FRAMES = range(5)


@dataclass
class SceneEntry:
    id: int
    name: str
    folder: str
    subfolder: str
    versions: list[dict]
    version: str                      # path of the chosen .xstage
    picked: bool = False              # the user chose the version by hand
    checked: bool = True
    use_range: bool = False
    start: int = 1
    end: int = 100
    status: str = PENDING
    result: RenderResult | None = None
    renders_moved: bool = False
    moved_to: str = ''                # where the scene folder is now, if moved
    move_error: str = ''
    error: str = ''                   # errors Harmony printed
    widgets: dict = field(default_factory=dict)

    @property
    def frame_range(self) -> tuple[int, int] | None:
        return (self.start, self.end) if self.use_range else None

    def reset(self):
        """Forget any earlier render of this scene."""
        self.status, self.result = PENDING, None
        self.renders_moved, self.moved_to = False, ''
        self.move_error, self.error = '', ''


# ── Custom widgets ─────────────────────────────────────────────────────────────

class _ComboBox(QComboBox):
    """Ignores the mouse wheel, so scrolling the table can't change it."""

    def wheelEvent(self, event):
        event.ignore()


class _SpinBox(QSpinBox):
    def wheelEvent(self, event):
        event.ignore()


class FrameRangeWidget(QWidget):
    """Full scene, or a start/end frame. Writes changes to its SceneEntry."""

    def __init__(self, entry: SceneEntry, info: SceneInfo | None, parent=None):
        super().__init__(parent)
        self._entry = entry
        length = info.stop if info else 0
        self._full = QRadioButton(f'Full ({length})' if length else 'Full')
        self._range = QRadioButton('Range')
        group = QButtonGroup(self)
        group.addButton(self._full)
        group.addButton(self._range)
        self._start, self._end = _SpinBox(), _SpinBox()
        last = length or 999_999
        entry.end = min(entry.end, last)
        entry.start = min(entry.start, entry.end)
        for spin, value in ((self._start, entry.start), (self._end, entry.end)):
            spin.setRange(1, last)
            spin.setValue(value)
            spin.setFixedWidth(72)
        (self._range if entry.use_range else self._full).setChecked(True)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(4, 0, 4, 0)
        for w in (self._full, self._range, self._start, QLabel('to'), self._end):
            lay.addWidget(w)
        lay.addStretch()

        self._range.toggled.connect(self._changed)
        self._start.valueChanged.connect(self._changed)
        self._end.valueChanged.connect(self._changed)
        self._changed()

    def _changed(self, *_):
        self._end.setMinimum(self._start.value())     # end can't precede start
        self._entry.use_range = self._range.isChecked()
        self._entry.start = self._start.value()
        self._entry.end = self._end.value()
        self._start.setEnabled(self._entry.use_range)
        self._end.setEnabled(self._entry.use_range)


def _duration(seconds: float) -> str:
    minutes, sec = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f'{hours}:{minutes:02}:{sec:02}' if hours else f'{minutes}:{sec:02}'


# ── Main window ────────────────────────────────────────────────────────────────

class MainWindow(QMainWindow):

    def __init__(self, settings: Settings | None = None, log_dir: str = ''):
        super().__init__()
        self.setWindowTitle('SadForge')
        self._settings = settings or Settings()
        self._log_dir = log_dir or os.path.join(
            QStandardPaths.writableLocation(
                QStandardPaths.StandardLocation.GenericDataLocation),
            'SadForge', 'logs')

        self._entries: list[SceneEntry] = []
        self._infos: dict[str, SceneInfo | None] = {}
        self._next_id = 1
        self._folder = ''
        self._scan: ScanWorker | None = None
        self._render: RenderWorker | None = None
        self._move: MoveWorker | None = None
        self._run_ids: list[int] = []       # entries in the current queue run
        self._run_frames: dict[int, int] = {}
        self._run_began = 0.0
        self._run_lines: list[str] = []
        self._current: int | None = None

        self._build_ui()
        self._ticker = QTimer(self)
        self._ticker.setInterval(1000)
        self._ticker.timeout.connect(self._update_progress)
        self._tray = QSystemTrayIcon(QApplication.windowIcon(), self)

        self.resize(1240, 820)
        geometry = self._settings.store.value('window/geometry')
        if geometry:
            self.restoreGeometry(geometry)
        self._detect_harmony()
        self._update_summary()
        self._refresh_controls()
        if folder := self._settings.text('folder'):
            self._set_folder(folder)

    # ── UI construction ────────────────────────────────────────────────────────

    def _button(self, text: str, slot, layout, tip: str = '') -> QPushButton:
        btn = QPushButton(text)
        btn.clicked.connect(lambda _checked=False: slot())
        btn.setToolTip(tip)
        layout.addWidget(btn)
        return btn

    def _build_ui(self):
        root = QWidget()
        self.setCentralWidget(root)
        vbox = QVBoxLayout(root)
        vbox.setContentsMargins(10, 10, 10, 10)
        vbox.setSpacing(8)

        title_bar = QHBoxLayout()
        title = QLabel('SadForge')
        font = QFont()
        font.setPointSize(20)
        font.setBold(True)
        title.setFont(font)
        version = QLabel(f'v{__version__}')
        version.setStyleSheet('color:#9E9E9E; font-size:13px;')
        version.setAlignment(Qt.AlignmentFlag.AlignBottom)
        title_bar.addWidget(title)
        title_bar.addWidget(version)
        title_bar.addStretch()
        self._button('Open Logs', self._open_logs, title_bar,
                     'Full Harmony output for every render')
        self._settings_btn = self._button('Settings…', self._open_settings, title_bar)
        vbox.addLayout(title_bar)

        # Step 1
        folder_box = QGroupBox('Step 1 — Select Scenes Folder')
        lay = QHBoxLayout(folder_box)
        self._browse_btn = self._button('Browse…', self._browse_folder, lay)
        self._folder_lbl = QLabel('No folder selected')
        self._folder_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        lay.addWidget(self._folder_lbl, 1)
        vbox.addWidget(folder_box)

        splitter = QSplitter(Qt.Orientation.Vertical)

        # Step 2
        table_box = QGroupBox('Step 2 — Review Scene Queue')
        lay = QVBoxLayout(table_box)
        bar = QHBoxLayout()
        self._all_btn = self._button('Check All', lambda: self._check_all(True), bar)
        self._none_btn = self._button('Check None', lambda: self._check_all(False), bar)
        self._up_btn = self._button('▲ Up', lambda: self._shift(-1), bar)
        self._down_btn = self._button('▼ Down', lambda: self._shift(1), bar)
        self._remove_btn = self._button('Remove Selected', self._remove_selected, bar)
        self._refresh_btn = self._button('Refresh', self._refresh, bar,
                                         'Look for new scenes and versions; keeps your choices')
        self._clear_done_btn = self._button(
            'Clear Completed', self._clear_completed, bar,
            'Take finished scenes off the list; no files are touched')
        self._clear_btn = self._button('Clear Queue', self._clear_queue, bar)
        bar.addSpacing(12)
        self._open_scene_btn = self._button('Open Scene Location', self._open_scene, bar)
        self._open_render_btn = self._button('Open Render Location', self._open_render, bar)
        bar.addStretch()
        self._count_lbl = QLabel()
        bar.addWidget(self._count_lbl)
        lay.addLayout(bar)

        self._table = QTableWidget(0, 5)
        self._table.setHorizontalHeaderLabels(
            ['', 'Status', 'Scene Name', 'Scene File', 'Frames'])
        hdr = self._table.horizontalHeader()
        for col, width in ((COL_CHECK, 34), (COL_STATUS, 135),
                           (COL_VERSION, 330), (COL_FRAMES, 350)):
            hdr.setSectionResizeMode(col, QHeaderView.ResizeMode.Interactive)
            self._table.setColumnWidth(col, width)
        hdr.setSectionResizeMode(COL_NAME, QHeaderView.ResizeMode.Stretch)
        self._table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self._table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._table.verticalHeader().setDefaultSectionSize(38)
        self._table.itemSelectionChanged.connect(self._refresh_controls)
        lay.addWidget(self._table)
        splitter.addWidget(table_box)

        # Step 3
        bottom = QWidget()
        bottom_lay = QVBoxLayout(bottom)
        bottom_lay.setContentsMargins(0, 0, 0, 0)
        ctrl_box = QGroupBox('Step 3 — Render Queue')
        ctrl = QVBoxLayout(ctrl_box)

        row = QHBoxLayout()
        row.addWidget(QLabel('Harmony:'))
        self._ver_combo = _ComboBox()
        self._ver_combo.setMinimumWidth(310)
        self._ver_combo.currentIndexChanged.connect(self._harmony_changed)
        row.addWidget(self._ver_combo)
        self._exe_btn = self._button('Browse…', self._browse_harmony_exe, row,
                                     'Add a Harmony program from another location')
        self._forget_btn = self._button('Forget', self._forget_exe, row,
                                        'Remove this custom location from the list')
        row.addSpacing(12)
        row.addWidget(QLabel('When done:'))
        self._power_combo = _ComboBox()      # not remembered, on purpose
        self._power_combo.addItem('Do nothing', power.NOTHING)
        self._power_combo.addItem('Sleep', power.SLEEP)
        self._power_combo.addItem('Shut down', power.SHUTDOWN)
        row.addWidget(self._power_combo)
        row.addStretch()
        self._retry_btn = self._button('Retry Failed', self._retry_failed, row)
        self._start_btn = self._button('▶  Start Render Queue', self._start_render, row)
        self._stop_btn = self._button('■  Stop', self._stop_render, row)
        for btn, color, hover in ((self._start_btn, GREEN, '#43A047'),
                                  (self._stop_btn, RED, '#E53935')):
            btn.setFixedHeight(36)
            btn.setStyleSheet(
                f'QPushButton{{background:{color};color:white;font-weight:bold;'
                'border-radius:4px;padding:0 16px;}'
                f'QPushButton:hover{{background:{hover};}}'
                'QPushButton:disabled{background:#BDBDBD;}')
        ctrl.addLayout(row)

        self._summary_lbl = QLabel()
        # Long paths must not force the window wider.
        self._summary_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._summary_lbl.setStyleSheet(f'color:{GREY};')
        ctrl.addWidget(self._summary_lbl)

        row = QHBoxLayout()
        self._prog_lbl = QLabel()
        self._prog_bar = QProgressBar()
        self._prog_bar.setTextVisible(False)     # the labels beside it say it all
        self._prog_bar.setFixedHeight(14)
        policy = self._prog_bar.sizePolicy()
        policy.setRetainSizeWhenHidden(True)
        self._prog_bar.setSizePolicy(policy)
        self._prog_bar.setVisible(False)
        self._time_lbl = QLabel()
        row.addWidget(self._prog_lbl)
        row.addWidget(self._prog_bar, 1)
        row.addWidget(self._time_lbl)
        ctrl.addLayout(row)
        bottom_lay.addWidget(ctrl_box)

        bar = QHBoxLayout()
        self._log_toggle = QToolButton()
        self._log_toggle.setText('Render Log')
        self._log_toggle.setCheckable(True)
        self._log_toggle.setAutoRaise(True)
        self._log_toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self._log_toggle.toggled.connect(self._show_log)
        bar.addWidget(self._log_toggle)
        bar.addStretch()
        self._clear_log_btn = self._button('Clear Log', lambda: self._log.clear(), bar)
        policy = self._clear_log_btn.sizePolicy()
        policy.setRetainSizeWhenHidden(True)
        self._clear_log_btn.setSizePolicy(policy)
        bottom_lay.addLayout(bar)
        self._log = QTextEdit()
        self._log.setReadOnly(True)
        self._log.setFont(QFont('Consolas', 9))
        self._log.document().setMaximumBlockCount(10_000)
        bottom_lay.addWidget(self._log, 1)

        self._bottom, self._splitter = bottom, splitter
        splitter.addWidget(bottom)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        vbox.addWidget(splitter, 1)
        self._show_log(False)

    def _show_log(self, on: bool):
        self._log.setVisible(on)
        self._clear_log_btn.setVisible(on)
        self._log_toggle.setArrowType(
            Qt.ArrowType.DownArrow if on else Qt.ArrowType.RightArrow)
        self._bottom.layout().activate()
        hint = self._bottom.sizeHint().height()
        # Collapsed, the space goes to the scene table.
        self._bottom.setMaximumHeight(16_777_215 if on else hint)
        if on:
            total = sum(self._splitter.sizes())
            self._splitter.setSizes([total - hint, hint])

    def _set_bar(self, color: str, value: int, total: int):
        """Show the progress bar. total 0 means busy with no known length."""
        self._prog_bar.setStyleSheet(
            'QProgressBar{border:1px solid #888;border-radius:4px;'
            'background:rgba(128,128,128,60);}'
            f'QProgressBar::chunk{{background:{color};border-radius:3px;}}')
        self._prog_bar.setRange(0, total)
        self._prog_bar.setValue(value)
        self._prog_bar.setVisible(True)

    # ── State ──────────────────────────────────────────────────────────────────

    def _busy(self) -> bool:
        return self._render is not None or self._move is not None

    def _refresh_controls(self):
        """Enable exactly what is safe right now. The queue is locked while busy."""
        busy, scanning = self._busy(), self._scan is not None
        idle = not busy and not scanning
        has, selected = bool(self._entries), bool(self._selected_rows())
        for widget, enabled in (
            (self._browse_btn, idle), (self._settings_btn, not busy),
            (self._refresh_btn, idle and bool(self._folder)),
            (self._all_btn, idle and has), (self._none_btn, idle and has),
            (self._clear_done_btn, idle and any(map(self._completed, self._entries))),
            (self._open_scene_btn, len(self._selected_rows()) == 1),
            (self._open_render_btn, len(self._selected_rows()) == 1),
            (self._clear_btn, idle and has), (self._remove_btn, idle and selected),
            (self._up_btn, idle and selected), (self._down_btn, idle and selected),
            (self._ver_combo, not busy), (self._exe_btn, not busy),
            (self._forget_btn, not busy and self._ver_combo.currentData()
             in self._settings.custom_exes),
            (self._start_btn, idle and has),
            (self._retry_btn, idle and any(e.status in (FAILED, STOPPED)
                                           for e in self._entries)),
            (self._stop_btn, self._render is not None and not self._render.stopped),
        ):
            widget.setEnabled(bool(enabled))
        for entry in self._entries:
            for key in ('check', 'version', 'frames'):
                if key in entry.widgets:
                    entry.widgets[key].setEnabled(not busy)
        n, checked = len(self._entries), sum(e.checked for e in self._entries)
        self._count_lbl.setText(
            'Scanning…' if scanning else f'{checked} of {n} scene{"s" * (n != 1)} checked')

    def _entry(self, entry_id: int) -> SceneEntry:
        return next(e for e in self._entries if e.id == entry_id)

    def _info(self, path: str) -> SceneInfo | None:
        if path not in self._infos:
            self._infos[path] = read_info(path)
        return self._infos[path]

    # ── Harmony ────────────────────────────────────────────────────────────────

    def _detect_harmony(self):
        installs = find_installations()
        saved = self._settings.text('harmony/selected')
        self._ver_combo.blockSignals(True)
        for inst in installs:
            self._ver_combo.addItem(inst['name'], inst['exe'])
        missing = []
        for exe in self._settings.custom_exes:
            if os.path.isfile(exe):
                self._ver_combo.addItem(f'Custom: {exe}', exe)
            else:
                missing.append(exe)
        if self._ver_combo.count() == 0:
            self._ver_combo.addItem('No Harmony installations found', None)
        index = self._ver_combo.findData(saved) if saved else 0
        self._ver_combo.setCurrentIndex(max(0, index))
        self._ver_combo.blockSignals(False)
        if installs:
            self._note(f'Found {len(installs)} Harmony installation(s). '
                       f'Latest: {installs[0]["name"]}')
        elif self._ver_combo.currentData() is None:
            self._alert('No Toon Boom Harmony installations found. Use Browse to '
                        'locate it.', RED)
        for exe in missing:
            self._alert(f'Saved Harmony location is not available right now: {exe}', ORANGE)

    def _harmony_changed(self):
        self._settings.set('harmony/selected', self._ver_combo.currentData() or '')
        self._refresh_controls()

    def _browse_harmony_exe(self):
        exe, _ = QFileDialog.getOpenFileName(
            self, 'Select Harmony Executable', '', 'Executables (*.exe)')
        if exe:
            self._add_exe(os.path.normpath(exe))

    def _add_exe(self, exe: str):
        index = self._ver_combo.findData(exe)
        if index < 0:
            if self._ver_combo.itemData(0) is None:
                self._ver_combo.removeItem(0)
            if exe not in self._settings.custom_exes:
                self._settings.custom_exes = self._settings.custom_exes + [exe]
            self._ver_combo.addItem(f'Custom: {exe}', exe)
            index = self._ver_combo.count() - 1
            self._note(f'Added custom Harmony location: {exe}')
        self._ver_combo.setCurrentIndex(index)
        self._harmony_changed()

    def _forget_exe(self):
        exe = self._ver_combo.currentData()
        self._settings.custom_exes = [e for e in self._settings.custom_exes if e != exe]
        self._ver_combo.removeItem(self._ver_combo.currentIndex())
        if self._ver_combo.count() == 0:
            self._ver_combo.addItem('No Harmony installations found', None)
        self._harmony_changed()

    # ── Settings and logs ──────────────────────────────────────────────────────

    def _open_settings(self):
        if SettingsDialog(self._settings, self).exec():
            self._update_summary()
            self._refresh_controls()

    def _update_summary(self):
        s, opts = self._settings, self._settings.render_options()
        parts = []
        if s.render_dest:
            parts.append(f'Move renders to {s.render_dest}')
        if s.scene_dest:
            parts.append(f'Move scenes to {s.scene_dest}')
        if not parts:
            parts.append('Finished files stay where they are')
        if opts.scale != 100:
            parts.append(f'Resolution {opts.scale}%')
        if opts.camera:
            parts.append(f'Camera {opts.camera}')
        if opts.threads:
            parts.append(f'{opts.threads} threads')
        if opts.pre_script or opts.post_script:
            parts.append('Custom scripts on')
        self._summary_lbl.setText('   •   '.join(parts))
        self._summary_lbl.setToolTip('\n'.join(parts))

    def _open_logs(self):
        os.makedirs(self._log_dir, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(self._log_dir))

    # ── Folder / scene loading ─────────────────────────────────────────────────

    def _browse_folder(self):
        folder = QFileDialog.getExistingDirectory(
            self, 'Select Scenes Folder', self._folder)
        if folder:
            self._entries = []
            self._rebuild_table()
            self._set_folder(os.path.normpath(folder))

    def _set_folder(self, folder: str):
        self._folder = folder
        self._folder_lbl.setText(folder)
        self._folder_lbl.setToolTip(folder)
        self._settings.set('folder', folder)
        self._refresh()

    def _refresh(self):
        if not self._folder or self._busy() or self._scan:
            return
        self._scan = ScanWorker(self._folder, self)
        self._scan.scanned.connect(self._on_scanned)
        self._scan.finished.connect(self._on_scan_finished)
        self._scan.start()
        self._refresh_controls()

    def _on_scan_finished(self):
        self._scan.deleteLater()
        self._scan = None
        self._refresh_controls()

    def _on_scanned(self, scenes: list[dict], infos: dict):
        """Merge a scan into the queue, keeping order and the user's choices."""
        self._infos = dict(infos)
        fresh = {s['folder']: s for s in scenes}
        kept = []
        for entry in self._entries:
            scene = fresh.pop(entry.folder, None)
            if scene is None:
                continue
            entry.versions = scene['versions']
            paths = [v['path'] for v in entry.versions]
            if not entry.picked or entry.version not in paths:
                if entry.version != paths[0]:
                    self._choose_version(entry, paths[0])
                entry.picked = False
            kept.append(entry)
        for scene in fresh.values():
            path = scene['versions'][0]['path']
            info = self._infos.get(path)
            kept.append(SceneEntry(
                id=self._next_id, name=scene['name'], folder=scene['folder'],
                subfolder=scene['subfolder'], versions=scene['versions'], version=path,
                end=info.stop if info and info.stop else 100))
            self._next_id += 1
        self._entries = kept
        self._rebuild_table()
        if scenes:
            self._note(f'Loaded {len(scenes)} scene(s) from {self._folder}')
        else:
            self._alert(f'No .xstage files found in {self._folder}', ORANGE)

    @staticmethod
    def _choose_version(entry: SceneEntry, path: str):
        """Switch version; an earlier result no longer applies to it."""
        entry.version = path
        entry.reset()
        entry.checked = True

    # ── Table ──────────────────────────────────────────────────────────────────

    def _rebuild_table(self, select: set[int] = frozenset()):
        scroll = self._table.verticalScrollBar().value()
        self._table.blockSignals(True)
        self._table.setRowCount(0)
        self._table.setRowCount(len(self._entries))
        for row, entry in enumerate(self._entries):
            self._build_row(row, entry)
        self._table.clearSelection()
        flags = QItemSelectionModel.SelectionFlag
        rows = [r for r, e in enumerate(self._entries) if e.id in select]
        for row in rows:
            self._table.selectionModel().select(
                self._table.model().index(row, COL_NAME), flags.Select | flags.Rows)
        self._table.blockSignals(False)
        self._table.verticalScrollBar().setValue(scroll)
        if rows:
            # Keep arrow keys and Shift-click working from the moved row.
            self._table.selectionModel().setCurrentIndex(
                self._table.model().index(rows[0], COL_NAME), flags.NoUpdate)
            self._table.scrollToItem(self._table.item(rows[0], COL_NAME))
        self._refresh_controls()

    def _build_row(self, row: int, entry: SceneEntry):
        check = QCheckBox()
        check.setChecked(entry.checked)
        check.setStyleSheet('margin-left:9px;')
        check.toggled.connect(lambda on, e=entry: self._on_checked(e, on))

        status = QLabel()
        status.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)

        item = QTableWidgetItem(
            entry.name + (f'   ({entry.subfolder})' if entry.subfolder else ''))

        combo = _ComboBox()
        for v in entry.versions:
            combo.addItem(v['label'], v['path'])
        combo.setCurrentIndex(max(0, combo.findData(entry.version)))
        combo.currentIndexChanged.connect(
            lambda _i, e=entry, c=combo: self._on_version_changed(e, c.currentData()))

        entry.widgets = {'check': check, 'status': status, 'name': item, 'version': combo}
        self._table.setCellWidget(row, COL_CHECK, check)
        self._table.setCellWidget(row, COL_STATUS, status)
        self._table.setItem(row, COL_NAME, item)
        self._table.setCellWidget(row, COL_VERSION, combo)
        self._show_version(row, entry)
        self._show_status(entry)

    def _show_version(self, row: int, entry: SceneEntry):
        """Fill in everything that depends on the chosen .xstage file."""
        info = self._info(entry.version)
        frames = FrameRangeWidget(entry, info)
        entry.widgets['frames'] = frames
        self._table.setCellWidget(row, COL_FRAMES, frames)

        tip = [entry.folder]
        for node in (info.writes if info else []):
            kind = 'movie' if node.is_movie else 'images'
            tip.append(f'Renders {kind} to: {display_path(node, entry.version)}')

        # Flag scenes whose output would fail or land somewhere unexpected.
        warning = ''
        if info is None:
            warning = 'SadForge could not read this scene file.'
        elif not info.writes:
            warning = 'No Write node is enabled, so Harmony has nothing to render.'
        elif folder := foreign_folder(info, entry.version):
            warning = (f'Renders to {folder}, which does not exist on this PC. '
                       'Harmony will create that folder and put the render there.')
        item = entry.widgets['name']
        if warning:
            tip.append(f'⚠ {warning}')
        item.setToolTip('\n\n'.join(tip))
        item.setData(Qt.ItemDataRole.DecorationRole, self.style().standardIcon(
            QStyle.StandardPixmap.SP_MessageBoxWarning) if warning else None)

    def _show_status(self, entry: SceneEntry):
        text, color = _STATUS[entry.status]
        if entry.move_error:
            text, color = '✓  Not moved', ORANGE
        elif entry.renders_moved:
            text = '✓  Moved'
        label = entry.widgets['status']
        label.setText(text)
        label.setToolTip(entry.move_error or (entry.error if entry.status == FAILED else ''))
        label.setStyleSheet(f'color:{color};font-weight:bold;padding-left:8px;')
        entry.widgets['name'].setBackground(
            _ROW_HIGHLIGHT if entry.status == IN_PROGRESS else QBrush())

    def _on_checked(self, entry: SceneEntry, on: bool):
        entry.checked = on
        self._refresh_controls()

    def _on_version_changed(self, entry: SceneEntry, path: str):
        self._choose_version(entry, path)
        entry.picked = True
        entry.widgets['check'].setChecked(True)
        self._show_version(self._entries.index(entry), entry)
        self._show_status(entry)
        self._refresh_controls()

    def _selected_rows(self) -> list[int]:
        return sorted({i.row() for i in self._table.selectedIndexes()})

    def _check_all(self, on: bool):
        for entry in self._entries:
            entry.widgets['check'].setChecked(on)

    def _shift(self, step: int):
        rows = self._selected_rows()
        if not rows or rows[0] + step < 0 or rows[-1] + step >= len(self._entries):
            return
        ids = {self._entries[r].id for r in rows}
        for r in (rows if step < 0 else reversed(rows)):
            self._entries.insert(r + step, self._entries.pop(r))
        self._rebuild_table(ids)

    def _remove_selected(self):
        rows = set(self._selected_rows())
        self._entries = [e for r, e in enumerate(self._entries) if r not in rows]
        self._rebuild_table()

    @staticmethod
    def _completed(entry: SceneEntry) -> bool:
        return entry.status == DONE and not entry.move_error

    def _clear_completed(self):
        self._entries = [e for e in self._entries if not self._completed(e)]
        self._rebuild_table()

    def _open_scene(self):
        entry = self._entries[self._selected_rows()[0]]
        self._open_folders([entry.moved_to or entry.folder])

    def _open_render(self):
        entry = self._entries[self._selected_rows()[0]]
        if entry.result and entry.result.outputs:
            files = [path for path, _ in entry.result.outputs]
        else:
            info = self._info(entry.version)
            files = [display_path(n, entry.version) for n in (info.writes if info else [])]
        self._open_folders(list(dict.fromkeys(map(os.path.dirname, files))))

    def _open_folders(self, folders: list[str]):
        found = [f for f in folders if os.path.isdir(f)]
        for folder in found:
            QDesktopServices.openUrl(QUrl.fromLocalFile(folder))
        if not found:
            self._alert(f'Folder does not exist yet: {folders[0]}' if folders
                        else 'This scene has no enabled Write node.', ORANGE)

    def _clear_queue(self):
        self._entries = []
        self._rebuild_table()

    # ── Rendering ──────────────────────────────────────────────────────────────

    def _retry_failed(self):
        self._start([e for e in self._entries if e.status in (FAILED, STOPPED)])

    def _start_render(self):
        self._start([e for e in self._entries if e.checked])

    def _start(self, entries: list[SceneEntry]):
        if self._busy() or self._scan:
            return
        exe = self._ver_combo.currentData()
        if not exe or not os.path.isfile(exe):
            self._alert('No valid Harmony program selected.', RED)
            return
        if not entries:
            self._alert('No scenes are checked.', RED)
            return
        for entry in entries:
            entry.reset()
            self._show_status(entry)

        self._run_ids = [e.id for e in entries]
        self._run_frames = {}
        self._run_began = time.monotonic()
        self._run_lines = []
        self._current = None
        jobs = [RenderJob(e.id, e.name, e.version, e.frame_range) for e in entries]
        self._render = RenderWorker(jobs, exe, self._settings.render_options(),
                                    self._log_dir, self)
        self._render.job_started.connect(self._on_job_started)
        self._render.frame_done.connect(self._on_frame_done)
        self._render.job_done.connect(self._on_job_done)
        self._render.log_line.connect(self._on_log_line)
        self._render.finished.connect(self._on_render_finished)
        self._render.start()
        self._set_bar(YELLOW, 0, 0)
        self._ticker.start()
        self._refresh_controls()

    def _stop_render(self):
        if self._render:
            self._note('Stopping the current render…', ORANGE)
            self._render.stop()
            self._refresh_controls()

    def _total_frames(self, entry: SceneEntry) -> int:
        """Expected frame count, or 0 if unknown."""
        if entry.use_range:
            return entry.end - entry.start + 1
        info = self._info(entry.version)
        return max(0, info.stop - info.start + 1) if info and info.stop else 0

    def _on_job_started(self, entry_id: int):
        entry = self._entry(entry_id)
        entry.status = IN_PROGRESS
        self._current = entry_id
        self._show_status(entry)
        self._table.scrollToItem(entry.widgets['name'])
        self._note(f'→ Started: {entry.name}', BLUE, bold=True)
        self._update_progress()

    def _on_frame_done(self, entry_id: int, frames: int):
        self._run_frames[entry_id] = frames
        self._update_progress()

    def _update_progress(self):
        if self._current is None or self._render is None:
            return
        entry = self._entry(self._current)
        position = self._run_ids.index(entry.id)
        total, done = self._total_frames(entry), self._run_frames.get(entry.id, 0)
        frames = f'frame {done} of {total}' if total else f'{done} frames'
        self._prog_lbl.setText(f'Scene {position + 1} of {len(self._run_ids)}: '
                               f'<b>{html.escape(entry.name)}</b>, {frames}')
        self._set_bar(YELLOW, min(done, total), total)

        elapsed = time.monotonic() - self._run_began
        text = f'Elapsed {_duration(elapsed)}'
        totals = [self._total_frames(self._entry(i)) for i in self._run_ids[position:]]
        rendered = sum(self._run_frames.values())
        if rendered and all(totals):
            left = max(0, sum(totals) - done) * elapsed / rendered
            text += f'   •   about {_duration(left)} left'
        self._time_lbl.setText(text)

    def _on_job_done(self, entry_id: int, result: RenderResult):
        entry = self._entry(entry_id)
        entry.status, entry.result = result.status, result
        if result.status == DONE:
            entry.widgets['check'].setChecked(False)    # Start won't redo it
        self._show_status(entry)
        word, color = {DONE: ('Completed', GREEN), FAILED: ('FAILED', RED),
                       STOPPED: ('Stopped', ORANGE)}[result.status]
        self._record(f'{word}: {entry.name} ({_duration(result.seconds)})', color)
        if result.status == DONE and not result.outputs:
            self._record(f'Harmony reported success for {entry.name}, but no new '
                         'render was found.', ORANGE)
        for path, _ in result.outputs[:1]:
            self._note(f'Rendered to {os.path.dirname(path)}')

    def _on_render_finished(self):
        stopped = self._render.stopped
        self._render.deleteLater()
        self._render = None
        self._current = None
        self._ticker.stop()
        if stopped:
            self._finish_run(stopped=True)
            return
        # Includes scenes left from an earlier run that was stopped or blocked.
        if not self._start_move(self._movable()):
            self._finish_run()

    # ── Moving ─────────────────────────────────────────────────────────────────

    def _movable(self) -> list[SceneEntry]:
        s = self._settings
        if not (s.render_dest or s.scene_dest):
            return []
        # A scene folder that is still here has not been moved yet.
        return [e for e in self._entries if e.status == DONE
                and (s.scene_dest or not e.renders_moved) and os.path.isdir(e.folder)]

    def _start_move(self, entries: list[SceneEntry]) -> bool:
        s = self._settings
        if not entries:
            return False
        jobs = [MoveJob(e.id, e.name, e.folder, e.result.outputs, e.renders_moved)
                for e in entries]
        self._move = MoveWorker(jobs, s.render_dest, s.scene_dest,
                                [e.folder for e in self._entries], self._folder, self)
        self._move.progress.connect(self._on_move_progress)
        self._move.moved.connect(self._on_moved)
        self._move.finished.connect(self._on_move_finished)
        self._set_bar(YELLOW, 0, 0)
        self._time_lbl.setText('')
        self._move.start()
        self._refresh_controls()
        return True

    def _on_move_progress(self, name: str):
        self._prog_lbl.setText(f'Moving: <b>{html.escape(name)}</b>')

    def _on_moved(self, entry_id: int, moves: list[tuple[str, str]], error: str):
        entry = self._entry(entry_id)
        entry.renders_moved = entry.renders_moved or bool(moves)
        entry.move_error = error
        for src, dst in moves:
            # Follow the files, so the Open buttons go where they are now.
            entry.result.outputs = [
                (dst + path[len(src):] if mover.is_inside(path, src) else path, movie)
                for path, movie in entry.result.outputs]
            if src == entry.folder:
                entry.moved_to = dst
        self._show_status(entry)
        if error:
            self._record(f'Not moved: {entry.name}: {error}', ORANGE)
        else:
            self._record(f'Moved: {entry.name}', GREEN)

    def _on_move_finished(self):
        self._move.deleteLater()
        self._move = None
        self._finish_run()

    # ── End of a queue ─────────────────────────────────────────────────────────

    def _finish_run(self, stopped: bool = False):
        run = [self._entry(i) for i in self._run_ids]
        counts = {s: sum(e.status == s for e in run) for s in _STATUS}
        unmoved = sum(bool(e.move_error) for e in self._entries)
        parts = [f'{counts[DONE]} rendered']
        if counts[FAILED]:
            parts.append(f'{counts[FAILED]} failed')
        if stopped:
            parts.append(f'{counts[STOPPED] + counts[PENDING]} not finished')
        if unmoved:
            parts.append(f'{unmoved} not moved')
        summary = ', '.join(parts)
        title = 'Queue stopped' if stopped else 'Queue finished'
        color = RED if counts[FAILED] else ORANGE if stopped or unmoved else GREEN
        elapsed = _duration(time.monotonic() - self._run_began)
        self._record(f'{title}: {summary}. Total time {elapsed}.', color)
        if stopped and counts[DONE] and (self._settings.render_dest
                                         or self._settings.scene_dest):
            self._note('Nothing was moved because the queue was stopped. '
                       'Completed scenes will move when the next queue finishes.')
        self._save_summary()

        self._prog_lbl.setText(f'<span style="color:{color}"><b>{title}:</b></span> {summary}')
        self._set_bar(color, 1, 1)
        self._time_lbl.setText(f'Total time {elapsed}')
        self._refresh_controls()
        if stopped:
            return
        QApplication.alert(self)
        self._tray.show()
        self._tray.showMessage(f'SadForge: {title.lower()}', summary)
        QTimer.singleShot(15_000, self._tray.hide)
        action = self._power_combo.currentData()
        if action != power.NOTHING:
            self._power_combo.setCurrentIndex(0)
            if power.CountdownDialog(action, self).exec():
                power.perform(action)

    def _save_summary(self):
        path = os.path.join(self._log_dir,
                            f'{time.strftime("%Y-%m-%d_%H%M%S")}_summary.txt')
        try:
            os.makedirs(self._log_dir, exist_ok=True)
            with open(path, 'w', encoding='utf-8') as f:
                f.write('\n'.join(self._run_lines) + '\n')
        except OSError as exc:
            self._note(f'Could not save the summary: {exc}', ORANGE)

    # ── Closing ────────────────────────────────────────────────────────────────

    def closeEvent(self, event):
        if self._render and not self._confirm_close():
            event.ignore()
            return
        # Checked second: a move can begin while that question is open.
        if self._move:
            QMessageBox.information(
                self, 'SadForge',
                'Files are still being moved. Please wait for that to finish.')
            event.ignore()
            return
        if self._render:
            self._render.finished.disconnect(self._on_render_finished)
            self._render.stop()
            self._render.wait()
            self._render = None
        if self._scan:
            self._scan.requestInterruption()
            self._scan.wait()
            self._scan.finished.disconnect(self._on_scan_finished)
            self._scan = None
        self._ticker.stop()
        self._settings.set('window/geometry', self.saveGeometry())
        self._tray.hide()
        event.accept()

    def _confirm_close(self) -> bool:
        return QMessageBox.question(
            self, 'SadForge', 'A render is still running. Stop it and close SadForge?'
        ) == QMessageBox.StandardButton.Yes

    # ── Log ────────────────────────────────────────────────────────────────────

    def _on_log_line(self, line: str):
        lower = line.lower()
        if 'error' in lower and self._current is not None:
            entry = self._entry(self._current)
            entry.error = (entry.error + '\n' + line).strip()
        self._note(line, RED if 'error' in lower or 'fatal' in lower
                   else ORANGE if 'warning' in lower else '')

    def _alert(self, text: str, color: str):
        """Log a message and show it by the progress bar, as the log may be hidden."""
        self._note(text, color)
        self._prog_lbl.setText(f'<span style="color:{color}">{html.escape(text)}</span>')

    def _record(self, text: str, color: str):
        """Log a line that also belongs in the saved queue summary."""
        self._run_lines.append(text)
        self._note(text, color, bold=True)

    def _note(self, text: str, color: str = '', bold: bool = False):
        body = html.escape(text)
        if bold:
            body = f'<b>{body}</b>'
        style = f' style="color:{color}"' if color else ''
        self._log.append(f'<span{style}>{body}</span>')
        bar = self._log.verticalScrollBar()
        bar.setValue(bar.maximum())
