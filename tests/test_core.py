"""Scene reading, scanning, command building and moving (no window)."""
import errno
import os
import unittest
from unittest import mock

from helpers import TempCase

import mover
import xstage
from harmony import build_command, is_harmless
from scanner import scan_scenes


class Reading(TempCase):
    def test_info(self):
        path = str(self.scene('SC01') / 'v1.xstage')
        info = xstage.read_info(path)
        self.assertEqual((info.start, info.stop, info.width, info.height), (1, 3, 3840, 2160))
        self.assertEqual([w.name for w in info.writes], ['Mov', 'Img'])   # not the disabled one
        self.assertEqual(info.cameras, ['Cam'])
        self.assertIsNone(xstage.foreign_folder(info, path))

    def test_unreadable(self):
        bad = self.queue / 'bad.xstage'
        bad.write_text('<project')
        self.assertIsNone(xstage.read_info(str(bad)))

    def test_foreign_folder(self):
        gone = self.tmp / 'gone'
        path = str(self.scene('SC01', movie=gone.as_posix() + '/$Scene/$Version_Name')
                   / 'v1.xstage')
        info = xstage.read_info(path)
        self.assertEqual(xstage.foreign_folder(info, path), str(gone / 'SC01'))
        self.assertEqual(xstage.display_path(info.writes[0], path), str(gone / 'SC01' / 'v1'))

    def test_outputs_with_special_characters(self):
        folder = self.scene('SC [01]')
        (folder / 'frames' / 'SC [01]').mkdir(parents=True)
        image = folder / 'frames' / 'SC [01]' / 'SC [01]_0001.png'
        image.touch()
        path = str(folder / 'v1.xstage')
        self.assertEqual(list(xstage.snapshot(xstage.read_info(path), path)), [str(image)])


class Scanning(TempCase):
    def test_scan(self):
        self.scene('EP02/SC01', 'old', 'new')
        inner = self.scene('SC00') / 'elements' / 'x'
        inner.mkdir(parents=True)
        (inner / 'ignored.xstage').touch()
        scenes = scan_scenes(str(self.queue))
        self.assertEqual([(s['name'], s['subfolder']) for s in scenes],
                         [('SC00', ''), ('SC01', 'EP02')])
        self.assertEqual(scenes[1]['versions'][0]['label'], 'new.xstage')


class Commands(unittest.TestCase):
    def test_command(self):
        self.assertEqual(build_command('h', 's'), ['h', '-batch', 's'])
        self.assertEqual(
            build_command('h', 's', (2, 3), (960, 540, '41'), 'Cam', 4, 'a.js', 'b.js'),
            ['h', '-batch', '-frames', '2', '3', '-res', '960', '540', '41', '-camera', 'Cam',
             '-renderThread', '4', '-preRenderScript', 'a.js', '-postRenderScript', 'b.js', 's'])

    def test_clfft_is_harmless(self):
        self.assertTrue(is_harmless(
            'Warning:  Program terminating, but clFFT resources not freed.'))
        self.assertFalse(is_harmless('Error occurred'))


class Moving(TempCase):
    def setUp(self):
        super().setUp()
        self.src = self.tmp / 'src'
        self.src.mkdir()
        (self.src / 'a.txt').write_text('a')
        self.dst = self.tmp / 'dst'

    def test_never_overwrites(self):
        self.dst.mkdir()
        with self.assertRaises(mover.MoveError):
            mover.safe_move(str(self.src), str(self.dst))
        self.assertTrue((self.src / 'a.txt').exists())

    def _across_drives(self):
        real = os.rename

        def rename(a, b):
            if a == str(self.src):
                raise OSError(errno.EXDEV, 'different drive')
            real(a, b)
        return mock.patch('mover.os.rename', rename)

    def test_across_drives(self):
        os.chmod(self.src / 'a.txt', 0o444)          # read-only files still move
        with self._across_drives():
            mover.safe_move(str(self.src), str(self.dst))
        self.assertEqual((self.dst / 'a.txt').read_text(), 'a')
        self.assertFalse(self.src.exists())
        os.chmod(self.dst / 'a.txt', 0o666)

    def test_failed_copy_keeps_original(self):
        with self._across_drives(), mock.patch('mover.shutil.copytree', side_effect=OSError('full')):
            with self.assertRaises(mover.MoveError):
                mover.safe_move(str(self.src), str(self.dst))
        self.assertTrue((self.src / 'a.txt').exists())
        self.assertFalse(self.dst.exists())

    def test_bad_copy_keeps_original(self):
        def short_copy(_src, tmp):
            os.mkdir(tmp)
        with self._across_drives(), mock.patch('mover.shutil.copytree', short_copy):
            with self.assertRaises(mover.MoveError):
                mover.safe_move(str(self.src), str(self.dst))
        self.assertTrue((self.src / 'a.txt').exists())
        self.assertEqual([p.name for p in self.tmp.iterdir() if 'dst' in p.name], [])

    def test_plan(self):
        s = os.path.join('C:\\', 'q', 'SC01')
        plan = mover.plan_renders(s, [
            (os.path.join(s, '_renders', 'v1.mov'), True),
            (os.path.join(s, 'frames', 'SC01', 'a1.png'), False),
            (os.path.join(s, 'frames', 'SC01', 'a2.png'), False),
            (os.path.join(s, 'frames', 'final-1.tga'), False),    # shared folder
        ], 'D:\\')
        self.assertEqual(plan, [
            (os.path.join(s, '_renders', 'v1.mov'), 'D:\\v1.mov'),
            (os.path.join(s, 'frames', 'final-1.tga'), 'D:\\SC01\\final-1.tga'),
            (os.path.join(s, 'frames', 'SC01'), 'D:\\SC01')])


if __name__ == '__main__':
    unittest.main()
