"""
Moves finished renders and scene folders. Never overwrites anything.
"""

import errno
import os
import re
import shutil
import stat
import uuid


class MoveError(Exception):
    """A move that was refused or failed; the message is shown to the user."""


def is_inside(path: str, folder: str) -> bool:
    path, folder = (os.path.normcase(os.path.abspath(p)) for p in (path, folder))
    return path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)


def _sizes(path: str) -> dict[str, int]:
    if os.path.isfile(path):
        return {'': os.path.getsize(path)}
    return {os.path.relpath(os.path.join(r, f), path): os.path.getsize(os.path.join(r, f))
            for r, _, files in os.walk(path) for f in files}


def _remove(path: str):
    def retry(func, p, _exc):
        os.chmod(p, stat.S_IWRITE)
        func(p)
    if os.path.isdir(path):
        shutil.rmtree(path, onexc=retry)
    else:
        try:
            os.remove(path)
        except PermissionError:
            retry(os.remove, path, None)


def safe_move(src: str, dst: str):
    """Rename when possible; across drives copy, verify, then delete the source."""
    if os.path.exists(dst):
        raise MoveError(f'already exists: {dst}')
    try:
        os.rename(src, dst)
        return
    except OSError as exc:
        if exc.errno != errno.EXDEV and getattr(exc, 'winerror', None) != 17:
            raise MoveError(f'could not move {src}: {exc.strerror}') from exc

    tmp = f'{dst}.sadforge-{uuid.uuid4().hex[:8]}'
    try:
        if os.path.isdir(src):
            shutil.copytree(src, tmp)
        else:
            shutil.copy2(src, tmp)
        if _sizes(src) != _sizes(tmp):
            raise MoveError(f'copy of {src} did not match the original')
        os.rename(tmp, dst)
    except (OSError, shutil.Error, MoveError) as exc:
        if os.path.exists(tmp):
            _remove(tmp)
        raise MoveError(f'could not copy {src}: {exc}') from exc
    try:
        _remove(src)
    except OSError as exc:
        raise MoveError(f'copied to {dst}, but the original could not be '
                        f'fully deleted: {src} ({exc.strerror})') from exc


def plan_renders(scene_dir: str, outputs: list[tuple[str, bool]], dest: str) -> list[tuple[str, str]]:
    """
    Return (source, target) pairs. Movies move as files. An image sequence
    moves as its whole folder when that folder belongs to it alone (such as
    frames/<scene>); otherwise its files go into dest/<scene name>/.
    """
    scene = os.path.basename(os.path.normpath(scene_dir))
    plan, folders = [], []
    for path, is_movie in outputs:
        if is_movie:
            plan.append((path, os.path.join(dest, os.path.basename(path))))
            continue
        parent = os.path.dirname(path)
        depth = (len(os.path.relpath(parent, scene_dir).split(os.sep))
                 if is_inside(parent, scene_dir) else 0)
        if depth >= 2:
            if parent not in folders:
                folders.append(parent)
        else:
            plan.append((path, os.path.join(dest, scene, os.path.basename(path))))
    # Folders go last so a movie stored inside one is moved out first.
    return plan + [(f, os.path.join(dest, os.path.basename(f))) for f in folders]


def check(plan: list[tuple[str, str]], scene_dir: str, dests: list[str]):
    """Raise MoveError if any part of the move would fail predictably."""
    for dest in dests:
        if not os.path.isdir(dest):
            raise MoveError(f'destination folder not found: {dest}')
        if is_inside(dest, scene_dir):
            raise MoveError(f'destination is inside the scene folder: {dest}')
    targets = [os.path.normcase(t) for _, t in plan]
    if len(set(targets)) != len(targets):
        raise MoveError('two items would have the same name at the destination')
    for src, dst in plan:
        if not os.path.exists(src):
            raise MoveError(f'no longer there: {src}')
        if os.path.exists(dst):
            raise MoveError(f'already exists: {dst}')


def move_all(plan: list[tuple[str, str]]):
    """Move everything in order; if one item can't move, put the others back."""
    done = []
    for src, dst in plan:
        try:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            safe_move(src, dst)
        except (MoveError, OSError) as exc:
            if os.path.exists(dst):
                raise      # arrived, but the original wasn't fully deleted
            try:
                for old_src, old_dst in reversed(done):
                    safe_move(old_dst, old_src)
            except MoveError as undo:
                raise MoveError(f'{exc}; some files are already at the '
                                f'destination and could not be put back ({undo})') from exc
            raise
        done.append((src, dst))


def _scene_code(name: str) -> str:
    """The last letters-plus-number part of a name: 'SQ01_SC001' -> 'sc001'."""
    codes = re.findall(r'[a-z]+\d+', name.lower())
    return codes[-1] if codes else ''


def remove_empty_wrappers(scene_dir: str, root: str):
    """
    After a scene has moved, delete the empty folders that wrapped it, such as
    SQ01_SC001/HB_102_SQ001_SC001. Only folders below root that carry the same
    scene code are removed, so ones like 'redo' or 'EP02' are kept.
    """
    code = _scene_code(os.path.basename(scene_dir))
    parent = os.path.dirname(os.path.abspath(scene_dir))
    while (code and is_inside(parent, root) and not is_inside(root, parent)
           and _scene_code(os.path.basename(parent)) == code):
        try:
            os.rmdir(parent)      # refuses if anything at all is inside
        except OSError:
            return
        parent = os.path.dirname(parent)
