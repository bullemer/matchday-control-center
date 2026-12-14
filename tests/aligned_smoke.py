"""Loopback switcher validation. Synthetic cameras carry the source frame number in their pixels."""
import argparse
import json
import os
import resource
from pathlib import Path
import subprocess as sp
import sys
import tempfile
import threading
import time

import av
from sync_smoke import free_port, stop
import media_engine as m
import aligned_frames
from camera_sync import Monitor
from aligned_switcher import Switcher
from sync_clock import p95


def source_cmd(ncam, base, size):
    # Draw once at low resolution, then scale before encoding. The loopback
    # inputs and all decoders still carry full-size H.264 at 30 fps.
    cmd = ['ffmpeg', '-nostdin', '-v', 'error', '-filter_threads', '1',
           '-re', '-f', 'lavfi', '-i', 'color=black:size=320x180:rate=30',
           '-f', 'lavfi', '-i', 'sine=frequency=523:sample_rate=48000']
    for i in range(ncam):
        delay = 3*i
        periods = [(180, 210), (258, 291), (354, 396), (450, 486)]
        # Leave extra startup time for four large synthetic encoders to settle.
        if ncam == 4 and size == '1920x1080':
            periods = [(a+450,b+450) for a,b in periods]
        enabled = '+'.join(f'between(n,{a+delay},{b+delay-1})' for a,b in periods)
        filters = [f"drawbox=color=white:t=fill:enable='{enabled}'"]
        # Four constant identity bits, 12 changing timecode bits. Downsample to 16x9 for validation.
        for bit in range(16):
            condition = f'mod(floor((n-{delay})/{2**bit}),2)' if bit < 12 else str(int(bit == 12+i))
            filters.append(f"drawbox=x=iw*{bit}/16:y=0:w=iw/16:h=ih/6:color=white:t=fill:enable='{condition}'")
        filters.append('scale=' + size.replace('x',':') + ':flags=neighbor')
        cmd += ['-map','0:v','-map','1:a','-vf',','.join(filters),'-c:v','libx264','-preset','ultrafast',
                '-threads','2','-tune','zerolatency','-g','30','-af',"volume='if(lt(mod(t,1),0.1),4,0.3)':eval=frame",
                '-c:a','aac','-ar','48000',
                '-muxdelay','0','-rtsp_transport','tcp','-f','rtsp',f'{base}/cam{i+1}']
    return cmd


def inspect(path):
    ids, stamps, times, audio, levels = [], [], [], [], []
    with av.open(str(path)) as c:
        for pkt in c.demux():
            for frame in pkt.decode():
                if isinstance(frame, av.AudioFrame):
                    audio.append(frame.time)
                    levels.append(max(abs(v) for v in memoryview(frame.planes[0]).cast('f')[:frame.samples:32]))
                else:
                    plane = frame.reformat(width=16, height=9, format='gray').planes[0]
                    bits = [x > 128 for x in bytes(plane)[:16]]
                    assert sum(bits[12:]) == 1, bits
                    ids.append(bits[12:].index(True)+1)
                    stamps.append(sum(1<<j for j,b in enumerate(bits[:12]) if b))
                    times.append(frame.time)
    steps = [(b-a)%4096 for a,b in zip(stamps,stamps[1:])]
    changes = [i for i in range(1,len(ids)) if ids[i] != ids[i-1]]
    assert times and audio, 'missing output track'
    print('first and last v/a', times[0],audio[0],times[-1],audio[-1], 'stamps', stamps[:24], flush=True)
    # Once per second the field tone gets louder. Match each rising edge to
    # the corresponding frame number, independent of container start times.
    edges = [audio[i] for i in range(1,len(audio)) if levels[i-1] < .12 <= levels[i]]
    expected = [t for i,t in enumerate(times) if (stamps[0]+i)%30 == 0 and times[0]+.5<t<times[-1]-.5]
    assert edges and expected
    deltas = [round(1000*(min(edges,key=lambda e: abs(e-t))-t),2) for t in expected]
    print("Audio marker minus picture (ms)", deltas[:20])
    residuals = [abs(d) for d in deltas]
    return dict(av_pulses=len(expected),av_p95_ms=p95(residuals),av_worst_ms=max(residuals),decoded=len(times), changes=len(changes), wrong_steps=sum(d!=1 for d in steps),
                cut_errors=sum(steps[i-1]!=1 for i in changes),
                video_gap_ms=round(max(b-a for a,b in zip(times,times[1:]))*1000,2),
                audio_gap_ms=round(max(b-a for a,b in zip(audio,audio[1:]))*1000,2),
                tone_ratio=round(sum(x>.001 for x in levels)/len(levels),4),
                av_end_delta_ms=round(1000*(times[-1]-audio[-1]),2))


def receive_changes(url, done, seen):
    """Timestamp first decoded frames at an independent local program subscriber."""
    with av.open(url, options={'rtsp_transport':'tcp','analyzeduration':'100000'},timeout=(5,4)) as feed:
        video = feed.streams.video[0]
        video.thread_count = 1
        for picture in feed.decode(video):
            when = time.monotonic()
            if done.is_set():
                break
            pixels = bytes(picture.reformat(width=16,height=9,format='gray').planes[0])
            bits = [x>128 for x in pixels[12:16]]
            if sum(bits) == 1:
                cam = 'cam' + str(bits.index(True)+1)
                if not seen or seen[-1][0] != cam:
                    seen.append((cam, when))


def check_director(engine, folder):
    """Inject detector results only. Use actual calibration, health, dwell and frame commits."""
    import ai_director as ai
    import pitch_map
    from play_state import Play
    from unittest.mock import patch, MagicMock
    cams = ['cam1','cam2']
    for c, role in zip(cams, ('tactical','left_goal')):
        ok, msg = m.set_camera_info(c,shot_role=role,wide=c=='cam1',shot_policy=dict(selection='auto'))
        assert ok, msg
    def observations():
        group, _ = aligned_frames.read(aligned_frames.path())
        rows = {c:dict(online=True,frame_t=time.time(),ball=dict(seen=True),score=75 if c=='cam2' else 45,
                       mapped=True,map_error=.5,framed=True) for c in cams}
        return dict(updated=time.time(),cams=rows,aligned=group,geometry=pitch_map.revision({}),
                    play=Play().update(0,[(c,-36,1,.8) for c in cams],[]))
    worker = MagicMock()
    worker.poll.return_value = None
    with patch.multiple(ai, _proc=worker, _read_state=observations, effective_pitch=lambda:{}, OUT=folder,
                        _settings=dict(enabled=True,suggest=True)):
        ai.arm()
        assert m.production_status()['armed']
        for _ in range(16):
            ai._update_suggestion(direct=True)
            if engine.current == 'cam2':
                break
            time.sleep(1)
        assert m.get_active_camera() == 'cam2' and m._cut_source == 'auto', m.production_status()
        assert m.switch_camera('cam1')[0]
        assert not m.director_take('cam2',observations()['aligned'])[0]
        assert engine.current == 'cam1' and m._cut_source == 'manual'
        m.disarm()
        assert not m.switch_camera('cam2',source='auto')[0]
        print('Automatic goal cut, manual override and disarm passed')


def run(args, folder):
    api, rtsp, rtmp = ports = [free_port() for _ in range(3)]
    assert len(set(ports)) == 3
    base = f'rtsp://127.0.0.1:{rtsp}'
    output = f'rtmp://127.0.0.1:{rtmp}/aligned'
    m.MEDIAMTX_API = f'http://127.0.0.1:{api}'
    cams = list(m.MATCH_CAMERAS[:args.inputs])
    config = folder/'media.yml'
    config.write_text(json.dumps(dict(logLevel='warn',api=True,apiAddress=f'127.0.0.1:{api}',
        rtspAddress=f'127.0.0.1:{rtsp}',rtspTransports=['tcp'],rtmp=True,rtmpAddress=f'127.0.0.1:{rtmp}',
        hls=False,webrtc=False,srt=False,moq=False,paths={c:{} for c in cams+['aligned','program','monitor']})))
    monitor = Monitor(base, m._recovery.generations)
    server = sp.Popen([m.MEDIAMTX_BIN, str(config)],cwd=folder)
    publisher = sink = engine = worker = baseline = None
    recording = folder/'out.mkv'
    width, height = (1280,720) if args.height==720 else (1920,1080)
    done = threading.Event()
    seen, requests, subscriber = [], [], None
    local, upstream = [], None
    try:
        time.sleep(.5)
        assert server.poll() is None
        publisher = sp.Popen(source_cmd(args.inputs, base, f'{width}x{height}'))
        monitor.start(cams,cams[0])
        for _ in range(40 if args.inputs == 4 and height == 1080 else 24):
            time.sleep(1)
            m._camera_status=m._paths()
            m._observe_inputs()
            rows = monitor.status()['cameras']
            if all(row['state'] in ('reference','measured') for row in rows.values()):
                break
        print('calibration', rows,flush=True)
        assert all(row['state'] in ('reference','measured') for row in rows.values())
        def poll_inputs():
            while not done.wait(1):
                m._camera_status = m._paths()
                m._observe_inputs()
        threading.Thread(target=poll_inputs, daemon=True).start()
        if args.program:
            m.sync_monitor, m._mediamtx_proc = monitor, server
            m.RTMP_BASE, m.RTSP_BASE = output.rsplit('/',1)[0], base
            m.ZMQ_ADDRESS = 'tcp://127.0.0.1:' + str(free_port())
            m.PROGRAM_SETTING = folder/'program.json'
            m.CAMERA_SETTING = folder/'cameras.json'
            m.FRAME_PATH = folder/'overlay.png'
            m.SCOREBOARD_PATH = str(folder/'scoreboard.txt')
            Path(m.SCOREBOARD_PATH).write_text('')
            m._mix['cam1']['on'] = True
            m._profile = f'{height}p'
            m.buffer_action('prepare', m._profile, args.delay)
            engine = monitor.switcher
            if args.detector:
                import ai_director as ai
                import test_pitch_map as maps
                points = maps.points(maps.pm.DEFAULT_PITCH, ["box_l_f","box_l_n","half_f","half_n","centre","box_r_n","circle_l"])
                (folder/'pitch.json').write_text(json.dumps(dict(cams=dict.fromkeys(cams, points))))
                worker = sp.Popen([str(ai.VENV_PYTHON), str(ai.WORKER), '--cams', ','.join(cams),
                     '--rtsp', base, '--no-hwaccel','--models',str(ai.MODELS),'--out',str(folder),
                     '--aligned',str(aligned_frames.path()),'--pitch',str(folder/'pitch.json'),'--fps','2'],
                     env=dict(os.environ,YOLO_OFFLINE='true',OMP_NUM_THREADS='3',MKL_NUM_THREADS='3'))
        else:
            engine = monitor.switcher = Switcher(monitor,output,width,height,args.delay/1000)
            engine.thread.start()
        for _ in range(100):
            if engine.frames >= 75 or engine.done.wait(.1):
                break
        print('preroll',engine.status(),flush=True)
        assert engine.frames>=75
        if args.program:
            assert aligned_frames.read(aligned_frames.path())
            assert m.buffer_action('take')['attached']
            output = m.RTMP_BASE + '/program'
            if args.director:
                check_director(engine, folder)
            subscriber = threading.Thread(target=receive_changes,args=(base+'/program',done,seen),daemon=True)
            subscriber.start()
            upstream = threading.Thread(target=receive_changes,args=(base+'/aligned',done,local),daemon=True)
            upstream.start()
        original = folder/'input.mkv'
        baseline = sp.Popen(['ffmpeg','-nostdin','-v','error','-i',f'rtmp://127.0.0.1:{rtmp}/cam1',
                             '-map','0','-c','copy',str(original)])
        sink = sp.Popen(['ffmpeg','-nostdin','-v','error','-i',output,'-map','0','-c','copy',str(recording)])
        time.sleep(3)
        began = time.monotonic()
        for i in range(args.cuts):
            next_cut = began + (i+1)*args.interval
            time.sleep(max(0, next_cut-time.monotonic()))
            dest = cams[(i+1)%len(cams)]
            requests.append((dest,time.monotonic()))
            ok, reason = m.switch_camera(dest) if args.program else engine.take(dest,lambda: True)
            if args.program:
                assert m.get_active_camera() == dest and m.production_status()['attached'], (reason, m.get_stream_status())
            assert ok, (reason,engine.status())
            if i%10 == 9:
                print(i+1,engine.status(),flush=True)
        time.sleep(1)
        if worker:
            state = json.loads((folder/'state.json').read_text())
            print('Detector', state['phase'], state.get('engine'),state.get('busy'),state.get('play'),state.get('aligned'))
            assert worker.poll() is None and state['aligned']['session'] == engine.session
            assert all(state['cams'][c]['mapped'] for c in cams)
        sink.terminate()
        sink.wait(timeout=8)
        baseline.terminate()
        baseline.wait(timeout=8)
        source = inspect(original)
        print('Source A/V p95',source['av_p95_ms'])
        peak_kib = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        row = dict(engine.status(), p95_ms=p95(engine.cut_ms), worst_ms=max(engine.cut_ms),
                   peak_kib=peak_kib, source_av_p95_ms=source["av_p95_ms"], **inspect(recording))
        if subscriber:
            assert [c for c,t in seen[1:]] == [c for c,t in requests], (seen, requests)
            times = [(b-a)*1000 for (_,a),(_,b) in zip(requests,seen[1:])]
            assert [c for c,t in local[1:]] == [c for c,t in requests]
            early = [(b-a)*1000 for (_,a),(_,b) in zip(requests,local[1:])]
            row.update(aligned_decode_p95_ms=round(p95(early),2))
            row.update(program_decode_p95_ms=round(p95(times),2),program_decode_worst_ms=round(max(times),2))
        print(json.dumps(row),flush=True)
        assert row['wrong_steps']==0 and row['changes']==args.cuts and row['cut_errors']==0 and row['p95_ms']<100
        assert row['av_p95_ms'] <= source['av_p95_ms'] + 1000/30, row
        assert row['audio_gap_ms']<30 and row['tone_ratio']>.99 and row['video_gap_ms']<40
    finally:
        done.set()
        if subscriber: subscriber.join(timeout=5)
        if upstream: upstream.join(timeout=5)
        if worker: stop(worker)
        if baseline and baseline.poll() is None: stop(baseline)
        if sink and sink.poll() is None: stop(sink)
        if args.program and m._relay_proc:
            m._kill_process(m._relay_proc)
        if engine: engine.stop()
        monitor.stop(wait=True)
        if publisher: stop(publisher)
        stop(server)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--delay',type=int,default=750)
    parser.add_argument('--director',action='store_true')
    parser.add_argument('--detector',action='store_true')
    parser.add_argument('--program',action='store_true')
    parser.add_argument('--inputs',type=int,choices=(2,3,4),default=2)
    parser.add_argument('--height',type=int,choices=(720,1080),default=720)
    parser.add_argument('--cuts',type=int,default=100)
    parser.add_argument('--interval',type=float,default=.16)
    with tempfile.TemporaryDirectory() as tmp:
        run(parser.parse_args(),Path(tmp))
