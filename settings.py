"""Saved preferences and the dialog for editing them."""

import os

from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
    QGroupBox, QHBoxLayout, QLabel, QLineEdit, QPushButton, QSpinBox,
    QVBoxLayout, QWidget,
)

from worker import RenderOptions


class Settings:
    """Typed access to the values SadForge remembers between sessions."""

    def __init__(self, store: QSettings | None = None):
        self.store = store or QSettings('SadForge', 'SadForge')

    def text(self, key: str) -> str:
        return self.store.value(key, '', str) or ''

    def flag(self, key: str) -> bool:
        return self.store.value(key, False, bool)

    def number(self, key: str, default: int) -> int:
        try:
            return int(self.store.value(key, default))
        except (TypeError, ValueError):
            return default

    def set(self, key: str, value):
        self.store.setValue(key, value)

    @property
    def custom_exes(self) -> list[str]:
        value = self.store.value('harmony/custom', [])
        return [value] if isinstance(value, str) else list(value or [])

    @custom_exes.setter
    def custom_exes(self, paths: list[str]):
        self.store.setValue('harmony/custom', paths)

    @property
    def render_dest(self) -> str:
        return self.text('move/renders_to') if self.flag('move/renders') else ''

    @property
    def scene_dest(self) -> str:
        return self.text('move/scenes_to') if self.flag('move/scenes') else ''

    def render_options(self) -> RenderOptions:
        return RenderOptions(
            scale=self.number('render/scale', 100),
            camera=self.text('render/camera'),
            threads=self.number('render/threads', 0),
            pre_script=self.text('render/pre_script'),
            post_script=self.text('render/post_script'),
        )


class _PathRow(QWidget):
    def __init__(self, value: str, script: bool = False):
        super().__init__()
        self._script = script
        self.edit = QLineEdit(value)
        self.edit.setMinimumWidth(380)
        browse = QPushButton('Browse…')
        browse.clicked.connect(self._browse)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.edit, 1)
        lay.addWidget(browse)

    def _browse(self):
        if self._script:
            path, _ = QFileDialog.getOpenFileName(
                self, 'Select Script', self.edit.text(), 'Harmony scripts (*.js)')
        else:
            path = QFileDialog.getExistingDirectory(self, 'Select Folder', self.edit.text())
        if path:
            self.edit.setText(os.path.normpath(path))

    def text(self) -> str:
        return self.edit.text().strip().strip('"')


class SettingsDialog(QDialog):
    def __init__(self, settings: Settings, parent=None):
        super().__init__(parent)
        self.setWindowTitle('SadForge Settings')
        self._s = settings
        opts = settings.render_options()

        move_box = QGroupBox('When the queue finishes, for scenes that rendered successfully')
        form = QFormLayout(move_box)
        self.move_renders = QCheckBox('Move renders to:')
        self.move_renders.setChecked(settings.flag('move/renders'))
        self.renders_to = _PathRow(settings.text('move/renders_to'))
        self.move_scenes = QCheckBox('Move scene folders to:')
        self.move_scenes.setChecked(settings.flag('move/scenes'))
        self.scenes_to = _PathRow(settings.text('move/scenes_to'))
        for check, row in ((self.move_renders, self.renders_to),
                           (self.move_scenes, self.scenes_to)):
            row.setEnabled(check.isChecked())
            check.toggled.connect(row.setEnabled)
            form.addRow(check, row)
        form.addRow(QLabel('Movies move as files, image sequences as their folder. '
                           'Nothing is ever overwritten.'))

        render_box = QGroupBox('Render options (all scenes)')
        form = QFormLayout(render_box)
        self.scale = QComboBox()
        for pct in (100, 75, 50, 25):
            self.scale.addItem('Full' if pct == 100 else f'{pct}%', pct)
        self.scale.setCurrentIndex(max(0, self.scale.findData(opts.scale)))
        self.scale.setToolTip('A movie Write node may use its own size, set inside Harmony.')
        self.camera = QLineEdit(opts.camera)
        self.camera.setPlaceholderText("Scene's default camera")
        self.threads = QSpinBox()
        self.threads.setRange(0, 256)
        self.threads.setSpecialValueText('Automatic')
        self.threads.setValue(opts.threads)
        self.pre = _PathRow(opts.pre_script, script=True)
        self.post = _PathRow(opts.post_script, script=True)
        form.addRow('Resolution:', self.scale)
        form.addRow('Camera name:', self.camera)
        form.addRow('Render threads:', self.threads)
        form.addRow('Script before each render:', self.pre)
        form.addRow('Script after each render:', self.post)

        self.error = QLabel()
        self.error.setStyleSheet('color:#F44336;')
        self.error.setWordWrap(True)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save
                                   | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        for w in (move_box, render_box, self.error, buttons):
            lay.addWidget(w)

    def _save(self):
        for check, row in ((self.move_renders, self.renders_to),
                           (self.move_scenes, self.scenes_to)):
            if check.isChecked() and not os.path.isdir(row.text()):
                self.error.setText(f'Folder not found: {row.text() or "(none chosen)"}')
                return
        for row in (self.pre, self.post):
            if row.text() and not os.path.isfile(row.text()):
                self.error.setText(f'Script not found: {row.text()}')
                return
        for key, value in {
            'move/renders': self.move_renders.isChecked(),
            'move/renders_to': self.renders_to.text(),
            'move/scenes': self.move_scenes.isChecked(),
            'move/scenes_to': self.scenes_to.text(),
            'render/scale': self.scale.currentData(),
            'render/camera': self.camera.text().strip(),
            'render/threads': self.threads.value(),
            'render/pre_script': self.pre.text(),
            'render/post_script': self.post.text(),
        }.items():
            self._s.set(key, value)
        self.accept()
