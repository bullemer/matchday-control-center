"""Per-recording tactical samples. Independent of the video files and session writer."""
import csv
import io
import json

import recordings
from tactics import Totals


def path(sid):
    return recordings._dir(sid) / 'tactics-v1.jsonl'


def append(sid, sample):
    session = recordings._load(sid)
    if not session['parts'] or not session['parts'][-1]['start'] or sample['stamp'] < session['parts'][-1]['start']:
        return False
    if recordings.free_bytes() < recordings.MIN_FREE_KEEP + recordings.JOIN_MARGIN:
        raise ValueError('Analysis log paused for recording disk space')
    offset = round(recordings._position(session, sample['stamp']), 3)
    # A power loss may leave a partial line. Keep it separate from the first
    # complete observation after restart so the reader can recover that row.
    row = json.dumps(dict(sample, offset=offset), separators=(',', ':'), allow_nan=False).encode()
    with path(sid).open('a+b') as f:
        prefix = b''
        if f.tell():
            f.seek(-1, 2)
            if f.read(1) != b'\n':
                prefix = b'\n'
        f.write(prefix + row + b'\n')
    return True


def samples(file):
    with file.open() as f:
        for line in f:
            try:
                row = json.loads(line)
            except ValueError:
                continue  # interrupted write
            yield row


def totals(sid):
    """What this recording has logged so far, so the live panel continues after an interruption."""
    result = Totals()
    try:
        for sample in samples(path(sid)):
            result.add(sample)
    except FileNotFoundError:
        pass
    return result


def review(file, limit=900):
    totals, frames, stride = Totals(), [], 1
    last = None
    for i, sample in enumerate(samples(file)):
        # Keep coverage boundaries even when the displayed timeline is downsampled.
        if (last is None or sample['epoch'] != last['epoch']
                or not 0 < sample['stamp'] - last['stamp'] <= 1
                or not 0 <= sample['offset'] - last['offset'] <= 1):
            coverage = {}
        coverage['until'] = sample['offset'] + 1
        sample['coverage'] = coverage
        totals.add(sample)
        last = sample
        if i % stride == 0:
            frames.append(sample)
        if len(frames) >= 2*limit:
            frames = frames[::2]
            stride *= 2
    if not last:
        raise ValueError('No analysis samples')
    if frames[-1] is not last:
        frames.append(last)
    return dict(totals=totals.report(), samples=frames)


def export(file):
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(['seconds', 'epoch', 'mode', 'sources', 'owner', 'ball_x', 'ball_y',
                     'track_id', 'team', 'x', 'y'])
    yield buf.getvalue()
    for row in samples(file):
        buf.seek(0)
        buf.truncate()
        key = 'xy' if row['mode'] == 'pitch' else 'uv'
        ball = (row['ball'] or {}).get(key) or ['', '']
        for p in row['players'] or [{}]:
            writer.writerow([row['offset'], row['epoch'], row['mode'], '+'.join(row['sources']),
                             row['owner'], *ball, p.get('id'), p.get('team'), *p.get(key, ['', ''])])
        yield buf.getvalue()
