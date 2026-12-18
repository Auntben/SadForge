"""
Background threads: scanning for scenes, rendering the queue, and moving
finished files. Signals are delivered on the UI thread.
"""

import os
import re
import subprocess
import threading
import time
from dataclasses import dataclass, field

from PyQt6.QtCore import QThread, pyqtSignal

import mover
import xstage
from harmony import build_command, is_harmless
from scanner import scan_scenes

# What Harmony 27 prints in batch mode.
_FRAME = re.compile(r'^Rendered frame (\d+)')
_WROTE = re.compile(r'^Write (.+)$')

# Windows flag: suppress the console window for child processes.
_CREATE_NO_WINDOW = 0x08000000

DONE, FAILED, STOPPED = 'success', 'failed', 'stopped'


@dataclass
class RenderJob:
    id: int
    name: str
    xstage: str
    frame_range: tuple[int, int] | None = None


@dataclass
class RenderOptions:
    scale: int = 100          # percent of the scene's own resolution
    camera: str = ''
    threads: int = 0          # 0 = let Harmony decide
    pre_script: str = ''
    post_script: str = ''


@dataclass
class RenderResult:
    status: str
    seconds: float
    log_path: str
    outputs: list[tuple[str, bool]] = field(default_factory=list)  # (path, is_movie)


@dataclass
class MoveJob:
    id: int
    name: str
    folder: str
    outputs: list[tuple[str, bool]]
    renders_moved: bool = False


class ScanWorker(QThread):
    # (list of scene dicts, {xstage path: SceneInfo or None})
    scanned = pyqtSignal(object, object)

    def __init__(self, folder: str, parent=None):
        super().__init__(parent)
        self._folder = folder

    def run(self):
        scenes = scan_scenes(self._folder, self.isInterruptionRequested)
        infos = {}
        for scene in scenes:
            if self.isInterruptionRequested():
                return
            path = scene['versions'][0]['path']
            infos[path] = xstage.read_info(path)
        if not self.isInterruptionRequested():
            self.scanned.emit(scenes, infos)


class RenderWorker(QThread):
    """Renders jobs one at a time."""

    job_started = pyqtSignal(int)
    frame_done = pyqtSignal(int, int)        # (job id, frames finished)
    job_done = pyqtSignal(int, object)       # (job id, RenderResult)
    log_line = pyqtSignal(str)

    def __init__(self, jobs: list[RenderJob], exe: str, options: RenderOptions,
                 log_dir: str, parent=None):
        super().__init__(parent)
        self._jobs = jobs
        self._exe = exe
        self._options = options
        self._log_dir = log_dir
        self._proc: subprocess.Popen | None = None
        self._lock = threading.Lock()
        self._stop = threading.Event()

    @property
    def stopped(self) -> bool:
        return self._stop.is_set()

    def stop(self):
        """Cancel the queue and kill the running render. Safe from any thread."""
        self._stop.set()
        self._kill()

    def run(self):
        for job in self._jobs:
            if self.stopped:
                break
            self.job_started.emit(job.id)
            self.job_done.emit(job.id, self._render(job))

    # ------------------------------------------------------------------ private

    def _command(self, job: RenderJob, info) -> list[str]:
        opt = self._options
        resolution = None
        if opt.scale != 100:
            if info and info.width and info.fov:
                # Even numbers: most video formats reject odd sizes.
                w, h = (max(2, round(v * opt.scale / 200) * 2)
                        for v in (info.width, info.height))
                resolution = (w, h, info.fov)
            else:
                self.log_line.emit('Warning: scene resolution unknown, rendering full size')
        if opt.camera and info and opt.camera not in info.cameras:
            self.log_line.emit(f'Warning: no camera named "{opt.camera}" in this scene; '
                               'Harmony will use its default camera')
        return build_command(self._exe, job.xstage, job.frame_range, resolution,
                             opt.camera, opt.threads, opt.pre_script, opt.post_script)

    def _render(self, job: RenderJob) -> RenderResult:
        began = time.monotonic()
        safe = re.sub(r'[^\w.-]+', '_', job.name)
        log_path = os.path.join(
            self._log_dir, f'{time.strftime("%Y-%m-%d_%H%M%S")}_{job.id}_{safe}.log')
        status, outputs = FAILED, []
        try:
            os.makedirs(self._log_dir, exist_ok=True)
            with open(log_path, 'w', encoding='utf-8') as log:
                status, outputs = self._run_harmony(job, log)
        except Exception as exc:
            # One bad scene must never end the rest of an overnight queue.
            self.log_line.emit(f'Error: {exc}')
        finally:
            self._kill()
            if self._proc:
                self._proc.stdout.close()
                self._proc = None
        if self.stopped and status != DONE:
            status = STOPPED
        return RenderResult(status, time.monotonic() - began, log_path, outputs)

    def _run_harmony(self, job: RenderJob, log) -> tuple[str, list]:
        info = xstage.read_info(job.xstage)
        before = xstage.snapshot(info, job.xstage)
        cmd = self._command(job, info)
        shown = '> ' + subprocess.list2cmdline(cmd)
        log.write(shown + '\n')
        self.log_line.emit(shown)

        with self._lock:
            if self.stopped:
                return STOPPED, []
            self._proc = subprocess.Popen(
                cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True, encoding='utf-8',
                errors='replace', creationflags=_CREATE_NO_WINDOW)

        frames, written = set(), []
        for line in self._proc.stdout:
            line = line.rstrip()
            if not line:
                continue
            log.write(line + '\n')
            log.flush()
            if not is_harmless(line):
                self.log_line.emit(line)
            if m := _FRAME.match(line):
                frames.add(int(m.group(1)))
                self.frame_done.emit(job.id, len(frames))
            elif m := _WROTE.match(line):
                written.append(os.path.normpath(m.group(1)))

        code = self._proc.wait()
        log.write(f'[exit code {code}]\n')
        if code != 0:
            if not self.stopped:
                self.log_line.emit(f'Error: Harmony exited with code {code}')
            return FAILED, []

        # Harmony names the images it writes, but not the movies, so also look
        # for files at the Write nodes' locations that are new or changed.
        found = {p: f[0] for p, f in xstage.snapshot(info, job.xstage).items()
                 if before.get(p) != f}
        for path in written:
            if path not in found and os.path.isfile(path):
                found[path] = False
        return DONE, sorted(found.items())

    def _kill(self):
        with self._lock:
            proc = self._proc
            if proc is None or proc.poll() is not None:
                return
            # /T also ends MediaServer.exe, which Harmony starts and would
            # otherwise leave running.
            subprocess.run(['taskkill', '/F', '/T', '/PID', str(proc.pid)],
                           capture_output=True, creationflags=_CREATE_NO_WINDOW)
            if proc.poll() is None:
                proc.kill()


class MoveWorker(QThread):
    """Moves renders and/or scene folders for scenes that rendered."""

    # (job id, [(from, to), ...], error message or '')
    moved = pyqtSignal(int, object, str)
    progress = pyqtSignal(str)

    def __init__(self, jobs: list[MoveJob], render_dest: str, scene_dest: str,
                 all_folders: list[str], root: str, parent=None):
        """
        Empty destinations are skipped. all_folders: every scene in the queue.
        root: the scenes folder the queue was loaded from.
        """
        super().__init__(parent)
        self._jobs = jobs
        self._render_dest = render_dest
        self._scene_dest = scene_dest
        self._all = all_folders
        self._root = root

    def run(self):
        for job in self._jobs:
            self.progress.emit(job.name)
            moves, error = [], ''
            try:
                plan, scene_plan = [], []
                if not job.outputs and not job.renders_moved:
                    raise mover.MoveError("couldn't find the rendered files")
                if self._render_dest and not job.renders_moved:
                    plan = mover.plan_renders(job.folder, job.outputs, self._render_dest)
                if self._scene_dest:
                    if any(f != job.folder and mover.is_inside(f, job.folder) for f in self._all):
                        raise mover.MoveError('another scene in the queue is inside this folder')
                    scene_plan = [(job.folder, os.path.join(
                        self._scene_dest, os.path.basename(job.folder)))]
                dests = [d for d in (self._render_dest if plan else '', self._scene_dest) if d]
                # Check everything first so a scene isn't left half-moved.
                mover.check(plan + scene_plan, job.folder, dests)
                mover.move_all(plan + scene_plan)
                moves = plan + scene_plan
                if scene_plan:
                    mover.remove_empty_wrappers(job.folder, self._root)
            except mover.MoveError as exc:
                error = str(exc)
            except Exception as exc:
                error = f'unexpected problem: {exc}'
            self.moved.emit(job.id, moves, error)
