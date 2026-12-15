"""Run in ai-venv. Optional positional clip runs both local PyTorch models on CPU."""
import json
from pathlib import Path
import statistics
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import cv2
import numpy as np
from director_scoring import Detection
from pitch_map import DEFAULT_PITCH, PitchMap
from tactical_tracking import Analysis
from tactical_feed import Feed
from tactics import Fusion, estimate

cfg = dict(home='#ff0000', away='#0000ff', run='test')
mapping = PitchMap([.08, 0, -51.2, 0, .09, -32.4, 0, 0, 1], DEFAULT_PITCH)
frame = np.zeros((720, 1280, 3), np.uint8)
frame[:, :640, 2] = 255
frame[:, 640:, 0] = 255
people = [Detection(110+i*50, 300, 22, 56, .9) for i in range(22)]
balls = [Detection(112, 325, 6, 6, .9)]


def test_tracking():
    a = Analysis(cfg, 5)

    def run(t, ps, cam='cam1', error=1):
        views = a.measure([(cam, frame, ps, balls, mapping)], {cam: t}, {cam: error})
        json.dumps(views, allow_nan=False)
        return views[cam]

    first = run(0, people)
    assert len(first['tracks']) == 22 and first['tracks'][0]['team'] is None
    other = run(.1, people, 'cam2')
    assert set(p['id'] for p in first['tracks']).isdisjoint(p['id'] for p in other['tracks'])
    low = run(.2, [Detection(111, 300, 22, 56, .38)])
    assert low['tracks'][0]['id'] == first['tracks'][0]['id']
    assert low['tracks'][0]['team'] == 'home'
    assert not run(.4, [])['tracks']
    again = run(.6, people)
    again['tracks'].sort(key=lambda p: p['uv'][0])
    assert again['tracks'][0]['id'] == first['tracks'][0]['id']
    assert again['tracks'][-1]['team'] == 'away'
    assert run(3, people)['tracks'][0]['id'] != first['tracks'][0]['id']
    for error in (None, 3.1):
        v = run(4, people, error=error)
        assert not v['mapped'] and not v['ball']['xy'] and all(not p['xy'] for p in v['tracks'])
    assert not run(6, [Detection(300, 300, 10, 14, .8)])['tracks'][0]['team']
    print('PASS tracking, second association, kits, missed frames, resets and unchecked maps')


def test_thread():
    from types import SimpleNamespace
    maps = SimpleNamespace(errors={'cam1': 1}, pitch=DEFAULT_PITCH, revision='r1')
    with tempfile.TemporaryDirectory() as folder:
        feed = Feed(Path(folder), 5)
        feed.path.write_text(json.dumps(dict(cfg, until=time.time()+60)))
        for i in range(3):
            result = dict(frame_t=time.time(), quality=dict(frozen=i == 2))
            last = feed.result
            feed.offer([('cam1', frame, people, balls, mapping)], [0], {'cam1': result}, maps, None, i)
            for _ in range(200):
                if feed.result is not last:
                    break
                time.sleep(.01)
            assert feed.result is not last and 'views' in feed.result, feed.result
            assert bool(feed.result['views']) == (i != 2)
            if last:
                assert feed.result['epoch'] != last['epoch']
        feed.path.unlink()
        feed.check_at = 0
        feed.offer([], [], {}, maps, None, 4)
        assert feed.result is None
    print('PASS worker lease, frozen feed and calibration reset')


def speed():
    a, f = Analysis(cfg, 5), Fusion()
    cams = ['cam1', 'cam2', 'cam3', 'cam4']
    items = [(c, frame, people, balls, mapping) for c in cams]
    elapsed = []
    for i in range(301):
        start = time.perf_counter()
        views = a.measure(items, dict.fromkeys(cams, i/5), dict.fromkeys(cams, 1))
        row = estimate(views, f, DEFAULT_PITCH)
        elapsed.append(1000*(time.perf_counter()-start))
        assert len(row['players']) == 22
        if i:
            assert row['owner'] == 'home'
    print('PASS 4 x 22 synthetic tracks, 301 groups, tracking + fusion median %.2f ms p95 %.2f ms' %
          (statistics.median(elapsed), sorted(elapsed)[285]))


def clip_test(path):
    from ai_director_worker import make_detector
    import torch
    torch.set_num_threads(3)
    model = make_detector(Path('models'), 'cpu')
    a = Analysis(cfg, 5)
    cap = cv2.VideoCapture(path)
    elapsed, counts, ids = [], [], set()
    for i in range(62):
        ok, image = cap.read()
        if not ok:
            break
        if i % 2:
            continue
        image = cv2.resize(image, (1280, 720))
        start = time.perf_counter()
        ps, bs = model.detect([image], [0])
        view = a.measure([('cam1', image, ps[0], bs[0], None)], {'cam1': i/10}, {})['cam1']
        elapsed.append(time.perf_counter()-start)
        counts.append(len(view['tracks']))
        ids.update(p['id'] for p in view['tracks'])
    cap.release()
    assert len(counts) >= 5 and max(counts) > 0
    print('PASS CPU clip frames', len(counts), 'track range', min(counts), max(counts), 'unique IDs', len(ids),
          'median seconds', round(statistics.median(elapsed[1:]), 3))


if __name__ == '__main__':
    test_tracking()
    test_thread()
    speed()
    if len(sys.argv) > 1:
        clip_test(sys.argv[1])
