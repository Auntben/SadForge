"""Drives the real window against a fake Harmony."""
import os
import subprocess
import sys
import time
import unittest
from unittest import mock

from helpers import HERE, TempCase

from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication

import power
import ui
import worker
from settings import Settings

app = QApplication.instance() or QApplication([])


def fake_command(_exe, path, *_options):
    return [sys.executable, str(HERE / 'fake_harmony.py'), path]


class App(TempCase):
    def setUp(self):
        super().setUp()
        self.errors = []
        hook = sys.excepthook
        sys.excepthook = lambda *exc: self.errors.append(exc)
        self.addCleanup(setattr, sys, 'excepthook', hook)
        for patch in (mock.patch.object(worker, 'build_command', fake_command),
                      mock.patch.object(ui.QSystemTrayIcon, 'showMessage'),
                      mock.patch.object(ui, 'find_installations', return_value=[])):
            patch.start()
            self.addCleanup(patch.stop)

    def open(self):
        self.settings = Settings(QSettings(str(self.tmp / 's.ini'), QSettings.Format.IniFormat))
        self.settings.custom_exes = [sys.executable]
        self.settings.set('folder', str(self.queue))
        win = ui.MainWindow(self.settings, str(self.tmp / 'logs'))
        self.addCleanup(win.close)
        self.wait(lambda: win._scan is None)
        return win

    def wait(self, done, seconds=15):
        end = time.monotonic() + seconds
        while not done():
            self.assertLess(time.monotonic(), end, 'timed out')
            app.processEvents()
            time.sleep(0.005)
        self.assertEqual(self.errors, [])

    def run_queue(self, win):
        win._start_btn.click()
        self.wait(lambda: not win._busy())

    def move_to(self, renders=True, scenes=True):
        for key, on in (('renders', renders), ('scenes', scenes)):
            (self.tmp / key).mkdir()
            self.settings.set(f'move/{key}', on)
            self.settings.set(f'move/{key}_to', str(self.tmp / key))

    def statuses(self, win):
        return [e.status for e in win._entries]

    def test_failure_does_not_stop_queue_and_retry(self):
        self.scene('A', 'fail')
        self.scene('B')
        win = self.open()
        self.run_queue(win)
        self.assertEqual(self.statuses(win), ['failed', 'success'])
        self.assertIn('1 rendered, 1 failed', win._prog_lbl.text())
        self.assertEqual([e.checked for e in win._entries], [True, False])
        log = win._log.toPlainText()
        self.assertIn('<b>not html</b>', log)
        self.assertNotIn('clFFT', log)
        self.assertEqual(len(win._entries[1].result.outputs), 4)
        self.assertIn('Error occurred', win._entries[0].widgets['status'].toolTip())
        self.assertIn(ui.RED, win._prog_bar.styleSheet())
        self.assertIn(str(self.queue / 'B' / '_renders' / 'v1'),
                      win._entries[1].widgets['name'].toolTip())
        with open(win._entries[1].result.log_path, encoding='utf-8') as f:
            self.assertIn('clFFT', f.read())
        win._retry_btn.click()
        self.assertEqual(len(win._run_ids), 1)
        self.wait(lambda: not win._busy())

    def test_locked_while_rendering_then_stop(self):
        folder = self.scene('A', 'old', 'slow')
        self.scene('B')
        win = self.open()
        win._start_btn.click()
        self.wait(lambda: win._run_frames)
        for entry in win._entries:
            for key in ('version', 'frames', 'check'):
                self.assertFalse(entry.widgets[key].isEnabled())
        for btn in (win._clear_btn, win._refresh_btn, win._browse_btn, win._start_btn):
            self.assertFalse(btn.isEnabled())
        win._stop_btn.click()
        self.wait(lambda: not win._busy())
        self.assertEqual(self.statuses(win), ['stopped', 'pending'])
        self.assertIn('Queue stopped', win._prog_lbl.text())
        self.assertTrue(win._entries[0].widgets['version'].isEnabled())
        self.assertChildGone(folder)

    def assertChildGone(self, folder):
        pid = (folder / 'child.pid').read_text()
        listed = subprocess.run(['tasklist', '/FI', f'PID eq {pid}'],
                                capture_output=True, text=True).stdout
        self.assertNotIn(f' {pid} ', listed)

    def test_close_while_rendering(self):
        folder = self.scene('A', 'slow')
        win = self.open()
        win._start_btn.click()
        self.wait(lambda: win._run_frames)
        with mock.patch.object(win, '_confirm_close', return_value=False):
            self.assertFalse(win.close())
        with mock.patch.object(win, '_confirm_close', return_value=True):
            render = win._render
            self.assertTrue(win.close())
        self.assertTrue(render.isFinished())
        self.assertChildGone(folder)

    def test_moves_only_successful_scenes(self):
        self.scene('A', 'fail')
        self.scene('B')
        win = self.open()
        self.move_to()
        self.run_queue(win)
        self.assertTrue((self.queue / 'A').exists())
        self.assertFalse((self.queue / 'B').exists())
        self.assertTrue((self.tmp / 'scenes' / 'B' / 'v1.xstage').exists())
        self.assertTrue((self.tmp / 'renders' / 'v1.mov').exists())
        self.assertEqual(len(list((self.tmp / 'renders' / 'B').iterdir())), 3)

    def test_move_conflict_leaves_everything_then_retries(self):
        folder = self.scene('A', 'a')
        self.scene('B', 'b')
        win = self.open()
        win._entries[1].widgets['check'].setChecked(False)
        self.move_to()
        clash = self.tmp / 'scenes' / 'A'
        clash.mkdir()
        self.run_queue(win)
        self.assertIn('1 not moved', win._prog_lbl.text())
        self.assertTrue((folder / '_renders' / 'a.mov').exists())
        clash.rmdir()
        win._entries[1].widgets['check'].setChecked(True)
        self.run_queue(win)          # renders B, then moves both
        self.assertFalse(folder.exists())
        self.assertTrue((clash / 'a.xstage').exists())

    def test_empty_wrappers_are_deleted(self):
        self.scene('SQ01_SC001/HB_SC001/HB_SC001')
        self.scene('SQ01_SC002/HB_SC002')
        (self.queue / 'SQ01_SC002' / 'notes.txt').touch()
        self.scene('redo/HB_SC003')
        self.scene('EP04/HB_SC004')
        win = self.open()
        self.move_to(renders=False)
        self.run_queue(win)
        self.assertEqual(len(list((self.tmp / 'scenes').iterdir())), 4)
        self.assertEqual(sorted(p.name for p in self.queue.iterdir()),
                         ['EP04', 'SQ01_SC002', 'redo'])

    def test_render_is_put_back_if_scene_is_in_use(self):
        folder = self.scene('A')
        win = self.open()
        self.move_to()
        real = os.rename

        def rename(src, dst):
            if src == str(folder):
                raise PermissionError(13, 'in use')
            real(src, dst)
        with mock.patch('mover.os.rename', rename):
            self.run_queue(win)
        self.assertIn('in use', win._entries[0].move_error)
        self.assertTrue((folder / '_renders' / 'v1.mov').exists())
        self.assertEqual(len(list((folder / 'frames' / 'A').iterdir())), 3)
        self.assertEqual(list((self.tmp / 'renders').iterdir()), [])
        win._entries[0].widgets['check'].setChecked(True)
        self.run_queue(win)
        self.assertFalse(folder.exists())

    def test_refresh_keeps_choices(self):
        self.scene('A', 'v1', 'v2')
        self.scene('B')
        win = self.open()
        combo = win._entries[0].widgets['version']
        combo.setCurrentIndex(1)
        win._entries[0].widgets['frames']._range.setChecked(True)
        win._entries[0].widgets['frames']._start.setValue(2)
        win._entries[1].widgets['check'].setChecked(False)
        win._table.selectRow(1)
        win._down_btn.click()                # already last: nothing happens
        win._up_btn.click()
        self.assertEqual([e.name for e in win._entries], ['B', 'A'])
        self.scene('C')
        win._refresh_btn.click()
        self.wait(lambda: win._scan is None)
        self.assertEqual([e.name for e in win._entries], ['B', 'A', 'C'])
        self.assertEqual([e.checked for e in win._entries], [False, True, True])
        self.assertTrue(win._entries[1].version.endswith('v1.xstage'))
        self.assertEqual(win._entries[1].frame_range, (2, 3))

    def test_log_collapsed_but_problems_still_shown(self):
        self.scene('A')
        win = self.open()
        self.assertTrue(win._log.isHidden())
        win._none_btn.click()
        win._start_btn.click()
        self.assertIn('No scenes are checked', win._prog_lbl.text())
        win._log_toggle.click()
        self.assertFalse(win._log.isHidden())

    def test_selection_follows_moved_rows(self):
        for name in 'ABCD':
            self.scene(name)
        win = self.open()
        win._table.selectRow(3)
        for row in (2, 1, 0, 0):
            win._up_btn.click()
            self.assertEqual(win._selected_rows(), [row])
        for row in (1, 2, 3):
            win._down_btn.click()
            self.assertEqual(win._selected_rows(), [row])
        self.assertEqual([e.name for e in win._entries], list('ABCD'))

    def test_open_buttons_follow_files_and_clear_completed(self):
        self.scene('A')
        self.scene('B', 'fail')
        win = self.open()
        opened = []
        with mock.patch.object(ui.QDesktopServices, 'openUrl',
                               lambda url: opened.append(os.path.normpath(url.toLocalFile()))):
            win._table.selectRow(0)
            win._open_render_btn.click()
            self.assertEqual(opened, [])
            self.assertIn('does not exist yet', win._prog_lbl.text())
            win._open_scene_btn.click()
            self.move_to()
            self.run_queue(win)
            win._open_scene_btn.click()
            win._open_render_btn.click()
        self.assertEqual(opened[:2], [str(self.queue / 'A'), str(self.tmp / 'scenes' / 'A')])
        self.assertEqual(set(opened[2:]),
                         {str(self.tmp / 'renders'), str(self.tmp / 'renders' / 'A')})
        win._clear_done_btn.click()
        self.assertEqual([e.name for e in win._entries], ['B'])
        self.assertFalse(win._clear_done_btn.isEnabled())

    def test_custom_harmony_is_remembered(self):
        custom = self.tmp / 'HarmonyPremium.exe'
        custom.touch()
        win = self.open()
        win._add_exe(str(custom))
        again = ui.MainWindow(self.settings, str(self.tmp / 'logs'))
        self.addCleanup(again.close)
        self.assertEqual(again._ver_combo.currentData(), str(custom))
        again._forget_btn.click()
        self.assertNotIn(str(custom), self.settings.custom_exes)

    def test_power_action_can_be_cancelled(self):
        self.scene('A')
        win = self.open()
        for accepted in (False, True):
            win._power_combo.setCurrentIndex(2)
            win._entries[0].widgets['check'].setChecked(True)
            with mock.patch.object(power, 'perform') as perform, \
                    mock.patch.object(power.CountdownDialog, 'exec', return_value=accepted):
                self.run_queue(win)
            self.assertEqual(perform.called, accepted)
            self.assertEqual(win._power_combo.currentData(), power.NOTHING)


if __name__ == '__main__':
    unittest.main()
