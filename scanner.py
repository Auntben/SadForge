"""
Scans a root folder for Toon Boom Harmony scenes (.xstage files).

Each folder holding .xstage files is one scene; its versions are sorted
newest-first by modification time, then by name.
"""

import os
from typing import Callable

# Harmony's own folders inside a scene; skipped because they can be huge.
_SCENE_INTERNALS = {'elements', 'frames', 'audio', 'palette-library',
                    'environments', 'jobs', '_renders'}


def scan_scenes(root_folder: str,
                cancelled: Callable[[], bool] = lambda: False) -> list[dict]:
    """
    Return a list of scene dicts, alphabetically sorted by folder name.

    Each dict:
        name      - scene folder name
        folder    - absolute path to the scene folder
        subfolder - where it sits below the root ('' if directly inside)
        versions  - list of dicts, newest first: label, path, mtime
    """
    root_folder = os.path.abspath(root_folder)
    scenes = []
    for folder, dirs, files in os.walk(root_folder):
        if cancelled():
            return []
        versions = []
        for name in files:
            if not name.lower().endswith('.xstage'):
                continue
            path = os.path.join(folder, name)
            try:
                mtime = os.stat(path).st_mtime
            except OSError:
                continue      # removed or unreadable since it was listed
            versions.append({'label': name, 'path': path, 'mtime': mtime})
        if not versions:
            continue
        dirs[:] = [d for d in dirs if d.lower() not in _SCENE_INTERNALS]
        versions.sort(key=lambda v: (v['mtime'], v['label'].lower()), reverse=True)
        sub = os.path.relpath(os.path.dirname(folder), root_folder)
        scenes.append({
            'name': os.path.basename(folder),
            'folder': folder,
            'subfolder': '' if sub in ('.', '..') else sub,
            'versions': versions,
        })
    scenes.sort(key=lambda s: (s['name'].lower(), s['folder'].lower()))
    return scenes
