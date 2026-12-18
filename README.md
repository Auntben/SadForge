# SadForge

A batch render queue for Toon Boom Harmony on Windows. Point it at a folder of
scenes, pick versions and frame ranges, and it renders them one at a time.

## Using it

1. **Select a scenes folder.** Every subfolder with `.xstage` files becomes a
   scene, with the newest version selected. A warning icon means the scene has
   no enabled Write node, or renders to a folder that isn't on this PC (hover
   for details).
2. **Review the queue.** Check the scenes to render, reorder them, and choose a
   version and frame range. The queue is locked while it renders.
3. **Start.** Finished scenes are unchecked, so starting again only renders what
   is left. Retry Failed re-runs failed and stopped scenes.

**Settings** can move renders and scene folders elsewhere once the queue
finishes. Only scenes that rendered successfully are moved, nothing is ever
overwritten, and nothing moves if you press Stop. Finished scenes that are still
in the list, after a Stop or a name clash, move when the next queue finishes.
Movies move as files; image sequences move as their whole folder. If a scene sat
inside an extra folder with the same scene code (`SQ01_SC001/HB_102_SQ001_SC001`),
that folder is deleted once it is empty.

Hover over a scene name to see where it renders to, or over a Failed status to see
why. The render log under the progress bar is collapsed until you click it.

**Open Logs** has Harmony's full output for each render, plus a summary of each
queue, in `%LOCALAPPDATA%\SadForge\logs`.

### The clFFT warning

Harmony sometimes prints `Program terminating, but clFFT resources not freed`
as it closes. It comes from Harmony's GPU maths library and doesn't affect the
render, so SadForge leaves it out of the window. It is still in the log files.

## Development

Needs Python 3.12 or newer.

    pip install -r requirements.txt
    python main.py
    python -m unittest discover tests

`build.bat` creates `dist\SadForge.exe`. The version number is in `version.py`.

| File | Purpose |
| --- | --- |
| `ui.py`, `settings.py`, `power.py` | Window, settings dialog, sleep/shut down |
| `worker.py` | Background scanning, rendering and moving |
| `harmony.py` | Finding Harmony and building its command line |
| `scanner.py`, `xstage.py` | Finding scenes and reading scene files |
| `mover.py` | Moving files safely |

Note: This project was vibe coded with Claude AI
