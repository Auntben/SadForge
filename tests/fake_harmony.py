"""
Stands in for Harmony in tests. The .xstage file name picks the behaviour:
'fail' exits with an error, 'slow' renders until killed, and anything else
writes a 3-frame PNG sequence and a movie.
"""
import os
import subprocess
import sys
import time

path = sys.argv[-1]
folder = os.path.dirname(path)
scene = os.path.basename(folder)
version = os.path.splitext(os.path.basename(path))[0]
out = sys.stdout.buffer


def say(data: bytes):
    out.write(data + b'\r\n')
    out.flush()


say(b'Harmony \x81\x8d <b>not html</b>')      # bytes that aren't valid text
if 'fail' in version:
    say(b'Error occurred')
    sys.exit(21)
if 'slow' in version:
    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
    with open(os.path.join(folder, 'child.pid'), 'w') as f:
        f.write(str(child.pid))
    say(b'Rendered frame 1')
    time.sleep(60)

frames = os.path.join(folder, 'frames', scene)
os.makedirs(frames, exist_ok=True)
os.makedirs(os.path.join(folder, '_renders'), exist_ok=True)
for n in range(1, 4):
    image = os.path.join(frames, f'{scene}_{n:04}.png')
    with open(image, 'w') as f:
        f.write('image')
    say(f'Write {image}'.encode())
    say(f'Rendered frame {n}'.encode())
with open(os.path.join(folder, '_renders', version + '.mov'), 'w') as f:
    f.write('movie')
say(b'Warning:  Program terminating, but clFFT resources not freed.')
