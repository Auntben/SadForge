"""Puts the PC to sleep or shuts it down after a queue, with time to cancel."""

import ctypes
import subprocess

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QDialog, QDialogButtonBox, QLabel, QVBoxLayout

NOTHING, SLEEP, SHUTDOWN = 'nothing', 'sleep', 'shutdown'


def perform(action: str):
    if action == SLEEP:
        ctypes.windll.powrprof.SetSuspendState(0, 0, 0)
    elif action == SHUTDOWN:
        # No /F: apps with unsaved work can still hold up the shutdown.
        subprocess.run(['shutdown', '/s', '/t', '0'], creationflags=0x08000000)


class CountdownDialog(QDialog):
    """Accepts itself when the countdown ends unless the user cancels."""

    def __init__(self, action: str, parent=None, seconds: int = 60):
        super().__init__(parent)
        self.setWindowTitle('SadForge')
        self._verb = 'go to sleep' if action == SLEEP else 'shut down'
        self._left = seconds
        self._label = QLabel()
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        buttons.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addWidget(self._label)
        lay.addWidget(buttons)
        self._update()
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(1000)

    def _update(self):
        self._label.setText(f'The queue is finished. This PC will {self._verb} '
                            f'in {self._left} seconds.')

    def _tick(self):
        self._left -= 1
        self._update()
        if self._left <= 0:
            self._timer.stop()
            self.accept()
