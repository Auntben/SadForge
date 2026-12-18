"""
Reads what SadForge needs from a Harmony .xstage file: scene length,
resolution, cameras, and where the enabled Write nodes put their output.
"""

import glob
import os
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

_TOKENS = re.compile(r'\$Version_Name|\$Scene|\$[A-Za-z]+|[*?\[]')


@dataclass
class WriteNode:
    name: str
    is_movie: bool
    template: str      # path as typed in Harmony, e.g. 'frames/$Scene/$Scene_'


@dataclass
class SceneInfo:
    start: int = 1
    stop: int = 0      # 0 = unknown
    width: int = 0
    height: int = 0
    fov: str = ''
    writes: list[WriteNode] = field(default_factory=list)
    cameras: list[str] = field(default_factory=list)


def _val(node, path: str, default: str = '') -> str:
    el = node.find(path)
    return el.get('val', default) if el is not None else default


def read_info(xstage: str) -> SceneInfo | None:
    """Return the scene's info, or None if the file can't be read."""
    try:
        root = ET.parse(xstage).getroot()
        info = SceneInfo()
        scenes = [s for s in root.iter('scene') if s.get('nbframes')]
        top = next((s for s in scenes if s.get('name') == 'Top'),
                   scenes[0] if scenes else None)
        if top is not None:
            info.start = int(top.get('startFrame') or 1)
            info.stop = int(top.get('stopFrame') or top.get('nbframes'))
        res = root.find('options/resolution')
        if res is not None and ',' in res.get('size', ''):
            w, h = res.get('size').split(',')[:2]
            info.width, info.height = int(w), int(h)
            info.fov = res.get('fov', '')
        for mod in root.iter('module'):
            kind = mod.get('type')
            if kind == 'CAMERA':
                info.cameras.append(mod.get('name', ''))
            elif kind == 'WRITE' and _val(mod, 'options/disabled') != 'true':
                movie = _val(mod, 'attrs/exportToMovie') == 'true'
                template = _val(
                    mod, 'attrs/moviePath' if movie else 'attrs/drawingName')
                if template:
                    info.writes.append(
                        WriteNode(mod.get('name', ''), movie, template))
        return info
    except (OSError, ET.ParseError, ValueError):
        return None


def output_pattern(node: WriteNode, xstage: str) -> str:
    """Glob pattern matching the files this Write node produces."""
    folder = os.path.dirname(os.path.abspath(xstage))
    scene = os.path.basename(folder)
    version = os.path.splitext(os.path.basename(xstage))[0]

    def expand(m: re.Match) -> str:
        tok = m.group()
        if tok == '$Version_Name':
            return glob.escape(version)
        if tok == '$Scene':
            return glob.escape(scene)
        return '*' if tok.startswith('$') else f'[{tok}]'

    path = os.path.join(glob.escape(folder), _TOKENS.sub(expand, node.template))
    return os.path.normpath(path) + ('.*' if node.is_movie else '[0-9]*')


def display_path(node: WriteNode, xstage: str) -> str:
    """Where this Write node renders to, for showing to the user."""
    folder = os.path.dirname(os.path.abspath(xstage))
    version = os.path.splitext(os.path.basename(xstage))[0]
    path = (node.template.replace('$Version_Name', version)
            .replace('$Scene', os.path.basename(folder)))
    return os.path.normpath(os.path.join(folder, path))


def snapshot(info: SceneInfo | None, xstage: str) -> dict[str, tuple]:
    """Map each existing output file to (is_movie, mtime, size)."""
    files = {}
    for node in (info.writes if info else []):
        for path in glob.glob(output_pattern(node, xstage)):
            if os.path.isfile(path) and '-temp.' not in os.path.basename(path):
                st = os.stat(path)
                files[path] = (node.is_movie, st.st_mtime_ns, st.st_size)
    return files


def foreign_folder(info: SceneInfo, xstage: str) -> str | None:
    """
    Return an output folder that is outside the scene and missing on this PC.
    Harmony would silently create it and report success.
    """
    for node in info.writes:
        if os.path.isabs(node.template):
            parent = os.path.dirname(output_pattern(node, xstage))
            if not glob.glob(parent):
                return os.path.dirname(display_path(node, xstage))
    return None
