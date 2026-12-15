"""Measure four-view estimation and 1080p graphic composition without cameras or models."""
from io import BytesIO
from pathlib import Path
from statistics import fmean, median
import sys
import time

from PIL import Image, ImageDraw

sys.path.append(str(Path(__file__).resolve().parents[1]))
from browser_overlay import BLANK
from pitch_map import DEFAULT_PITCH
from tactical_graphic import compose
from tactics import Fusion, estimate


def measure(label, count, operation):
    times = []
    for i in range(count+5):
        start = time.perf_counter_ns()
        operation(i)
        if i >= 5:
            times.append((time.perf_counter_ns()-start)/1e6)
    print(f'{label:30} {fmean(times):7.2f} {median(times):7.2f} {sorted(times)[int(.95*count)]:7.2f}')


def main():
    views = {}
    for j in range(4):
        players = [dict(id=i, xy=[i*4-44+j*.1, i%4*6], team='home' if i < 11 else 'away') for i in range(22)]
        views[f'cam{j+1}'] = dict(stamp=100, tracks=players, cells=list(range(160)), mapped=True, ball=None)
    fusion = Fusion()

    def update(i):
        for v in views.values():
            v['stamp'] = 100+i*.2
        return estimate(views, fusion, DEFAULT_PITCH)

    print('Milliseconds per update           mean  median     p95')
    measure('Four views × 22 tracks', 600, update)
    row = update(605)
    assert len(row['players']) == 22
    row['kits'] = dict(home='#ff0000', away='#0000ff')
    scores = []
    for colour in ['#00ff00ee', '#0000ffee']:
        base = Image.open(BytesIO(BLANK)).convert('RGBA')
        ImageDraw.Draw(base).rectangle((20, 20, 550, 180), fill=colour)
        buf = BytesIO()
        base.save(buf, format='PNG')
        scores.append(buf.getvalue())

    def render(i, png):
        row['players'][0]['xy'][0] = i%30
        return compose(png, row)

    measure('Blank scoreboard', 45, lambda i: render(i, BLANK))
    measure('Unchanged scoreboard', 45, lambda i: render(i, scores[0]))
    measure('New scoreboard every frame', 45, lambda i: render(i, scores[i%2]))
    measure('5 fps, new score once/s', 100, lambda i: render(i, scores[i//5%2]))


if __name__ == '__main__':
    main()
