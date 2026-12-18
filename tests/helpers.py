import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
HERE = Path(__file__).parent
sys.path.insert(0, str(HERE.parent))

XSTAGE = '''<?xml version="1.0" encoding="UTF-8"?>
<project><options><resolution size="3840,2160" fov="41.112"/></options>
<scenes><scene name="Top" nbframes="3" startFrame="1" stopFrame="3"><rootgroup><nodeslist>
<module type="CAMERA" name="Cam"/>
<module type="WRITE" name="Mov"><options/><attrs><exportToMovie val="true"/>
 <moviePath val="{movie}"/><drawingName val="frames/final-"/></attrs></module>
<module type="WRITE" name="Img"><options/><attrs><exportToMovie val="false"/>
 <moviePath val="frames/output"/><drawingName val="frames/$Scene/$Scene_"/></attrs></module>
<module type="WRITE" name="Off"><options><disabled val="true"/></options><attrs>
 <exportToMovie val="true"/><moviePath val="off"/></attrs></module>
</nodeslist></rootgroup></scene></scenes></project>'''


class TempCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.queue = self.tmp / 'queue'
        self.queue.mkdir()

    def scene(self, name, *versions, movie='_renders/$Version_Name'):
        folder = self.queue / name
        folder.mkdir(parents=True)
        for i, version in enumerate(versions or ('v1',)):
            path = folder / f'{version}.xstage'
            path.write_text(XSTAGE.format(movie=movie))
            os.utime(path, (1000 + i, 1000 + i))      # the last one is newest
        return folder
