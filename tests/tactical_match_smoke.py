"""Accelerated 90-minute two-camera match. No video or model inference."""
import json
from pathlib import Path
import sys
import tempfile
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pitch_map
import recordings
import tactical_history
from tactics import estimate, Fusion, Totals


def run():
    sid = recordings.create_session('720p', 'Full synthetic match')
    recordings.new_part(sid)
    recordings.part_started(sid, 1000)
    fusion, totals = Fusion(), Totals()
    start = time.perf_counter()
    for i in range(10801):
        stamp = 1000+i*.5
        views = {}
        for cam, dx in [('cam1', 0), ('cam2', .2)]:
            players = [dict(id=k+1, team='home' if k<11 else 'away',
                            xy=[(k-10)*4+dx, (k%4-2)*7]) for k in range(22)]
            # 45 minutes each. Track positions and visibility are controlled.
            views[cam] = dict(mapped=True, tracks=players, stamp=stamp, cells=range(160),
                              ball={'xy': players[7 if i<5400 else 13]['xy']})
        row = estimate(views, fusion, pitch_map.DEFAULT_PITCH)
        row.update(epoch='one', kits=dict(home='#ff0000', away='#0000ff'))
        assert len(row['players']) == 22
        totals.add(row)
        assert tactical_history.append(sid, row)
    file = tactical_history.path(sid)
    end = time.perf_counter()
    report = tactical_history.review(file)
    assert report['totals'] == totals.report()
    assert report['totals']['seconds'] == dict(home=2700,away=2700,unknown=0)
    assert report['samples'][0]['offset']==0 and report['samples'][-1]['offset']==5400
    assert len(report['samples']) <= 1800
    assert sum(report['totals']['heat']['home']) == 11*5400
    size = len(json.dumps(report, separators=(',', ':')))
    print('PASS 90 simulated minutes · 10,801 groups · 22 tracks · 2,700 s per team · %.1f s processing · '
          '%.1f MB history · %.1f MB review in %.2f s' %
          (end-start, file.stat().st_size/1e6, size/1e6, time.perf_counter()-end))


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as tmp, patch.object(recordings, 'RECORDINGS_DIR', Path(tmp)):
        run()
