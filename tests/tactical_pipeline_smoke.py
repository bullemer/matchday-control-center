"""Real worker, both CPU models and app service, isolated from production and cameras."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ai_director as ai
import camera_control
import media_engine as media
import pitch_map
import recordings
import tactical_history
from tactical_service import Service


def run(root):
    # Crop a locally bundled photo to exercise a moving image. No external media or models.
    asset = next(ai.VENV_PYTHON.parents[1].glob('lib/python*/site-packages/ultralytics/assets/zidane.jpg'))
    frames = []
    for x in range(0, 80, 10):
        frames.append(subprocess.check_output(['ffmpeg', '-v', 'error', '-i', str(asset),
                      '-vf', f'crop=1200:674:{x}:20,scale=1280:720', '-frames:v', '1', '-f', 'mjpeg', '-']))
    s = Service()
    sid = recordings.create_session('720p', 'Test')
    recordings.new_part(sid)
    recordings.part_started(sid, time.time())
    command = [str(ai.VENV_PYTHON), str(ai.WORKER), '--cams', 'cam1', '--out', str(root),
               '--models', str(ai.MODELS), '--rtsp', 'rtsp://127.0.0.1:1', '--no-hwaccel',
               '--aligned', str(root/'frames'), '--pitch', str(root/'pitch.json'), '--fps', '5']
    proc = subprocess.Popen(command, env=dict(os.environ, CUDA_VISIBLE_DEVICES='', OMP_NUM_THREADS='3'))
    try:
        s.configure(dict(enabled=True))
        started = time.monotonic()
        tick, samples, previous, mapped = 0, [], None, False
        while time.monotonic()-started < 60:
            assert proc.poll() is None, proc.returncode
            jpeg = frames[tick % len(frames)]
            meta = dict(session='test', tick=tick*3, mono=time.monotonic(), tokens={'cam1':'x'},
                        sizes={'cam1':len(jpeg)})
            (root/'frames.tmp').write_bytes(json.dumps(meta).encode()+b'\n'+jpeg)
            (root/'frames.tmp').replace(root/'frames')
            tick += 1
            s.step()
            report = s.status()
            sample = report['sample']
            if sample and sample['stamp'] != previous and sample['players']:
                previous = sample['stamp']
                if sample['mode'] == 'image':
                    assert report['preview'] and not report['showing']
                    samples.append(sample)
                    if len(samples) >= 3 and not mapped:
                        # Synthetic projection for transport checks only.
                        marks = pitch_map.landmarks(pitch_map.DEFAULT_PITCH)
                        points = [dict(x=.5+x/106, y=.5+y/69, mark=k) for k, (_, x, y) in list(marks.items())[:7]]
                        ai._pitch['cams'] = {'cam1': points}
                        ai._write_if_changed(root/'pitch.json', json.dumps(ai.effective_pitch()))
                        mapped = True
                else:
                    assert sample['epoch'] != samples[0]['epoch']
                    assert all(p['xy'] for p in sample['players'])
                    samples.append(sample)
                    if sum(r['mode']=='pitch' for r in samples) >= 3:
                        break
            time.sleep(.1)
        else:
            raise AssertionError((s.note, len(samples), ai._read_state().get('phase')))
        time.sleep(1.1)
        s.step()
        assert s.status()['sample'] is None
        s.configure(dict(enabled=False))
        history = list(tactical_history.samples(tactical_history.path(sid)))
        assert {r['mode'] for r in history} == {'image', 'pitch'}
        assert not any('preview' in r for r in history)
        print('PASS CPU worker → service → recording, checked projection, stale timeout,',
              len(samples), 'fresh samples and', len(history), 'log entries')
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as tmp, patch.object(ai, 'OUT', Path(tmp)), \
            patch.object(recordings, 'RECORDINGS_DIR', Path(tmp)), patch.dict(ai._settings, enabled=True), \
            patch.object(ai, '_pitch', dict(pitch=pitch_map.DEFAULT_PITCH, cams={})), \
            patch.object(ai, '_mounts', return_value={'cam1':'fixed'}), \
            patch.object(media, 'tactical_recording', side_effect=lambda: (next(Path(tmp).glob('*/session.json')).parent.name, True)), \
            patch.object(camera_control, 'recovery_inputs', return_value=({}, {})), \
            patch.object(media, 'camera_readiness', return_value={'cam1': dict(state='ready', generation=1)}):
        run(Path(tmp))
