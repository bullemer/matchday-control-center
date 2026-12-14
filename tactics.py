"""Pitch-space estimates. Coordinates in metres, origin at centre, +y towards the near side."""
from math import dist
from statistics import fmean

TEAMS = ('home', 'away')
NX, NY = 16, 10


def compatible(a, b):
    return not a or not b or a == b


def centre(points):
    return [round(fmean(axis), 2) for axis in zip(*points)]


class Fusion:
    """One detection per camera per cluster, then associate across time by shared local IDs."""
    def __init__(self):
        self.previous = {}
        self.counter = 0

    def players(self, views, stamp):
        clusters = []
        for cam, view in sorted(views.items()):
            for p in view['tracks']:
                if p['xy'] is None:
                    continue
                choices = [(dist(c['xy'], p['xy']), i) for i, c in enumerate(clusters)
                           if cam not in c['members'] and compatible(c['team'], p['team'])
                           and all(dist(q, p['xy']) <= 1.6 for q in c['points'])]
                choices.sort()
                # Abstain from joining near-ties in a crowd.
                if choices and (len(choices) == 1 or choices[1][0]-choices[0][0] > .45):
                    c = clusters[choices[0][1]]
                else:
                    c = dict(members={}, points=[], team=None)
                    clusters.append(c)
                c['members'][cam] = p['id']
                c['team'] = c['team'] or p['team']
                c['points'].append(p['xy'])
                c['xy'] = p['xy'] if len(c['points']) == 1 else centre(c['points'])

        self.previous = {k: v for k, v in self.previous.items() if 0 < stamp-v[0] <= 1.2}
        used = set()
        for c in sorted(clusters, key=lambda x: -len(x['members'])):
            del c['points']
            candidates = []
            for ident, (last, old) in self.previous.items():
                if ident in used or not compatible(c['team'], old['team']):
                    continue
                overlap = c['members'].keys() & old['members'].keys()
                shared = any(old['members'][cam] == c['members'][cam] for cam in overlap)
                d = dist(c['xy'], old['xy'])
                if shared and d < 2+11*(stamp-last):
                    candidates.append((0, d, ident))
                elif not overlap and c['team'] and c['team'] == old['team'] and d < 1.5:
                    candidates.append((1, d, ident))
            candidates.sort()
            if candidates and (not candidates[0][0] or len(candidates) == 1):
                ident = candidates[0][2]
            else:
                self.counter += 1
                ident = self.counter
            used.add(ident)
            c['id'] = ident
            self.previous[ident] = stamp, c
        return clusters


def estimate(views, fusion, pitch):
    stamp = max(v['stamp'] for v in views.values())
    mapped = {k: v for k, v in views.items() if v['mapped']}
    if not mapped:
        v = next(iter(views.values()))
        return dict(stamp=stamp, mode='image', players=v['tracks'], ball=v['ball'], sources=list(views),
                    owner=None, shape={}, control=[])
    players = fusion.players(mapped, stamp)
    balls = [v['ball']['xy'] for v in mapped.values() if v['ball'] and v['ball']['xy']]
    agreed = balls and all(dist(a, b) <= 3 for a in balls for b in balls)
    ball = dict(xy=centre(balls)) if agreed else None
    owner = None
    if ball and players:
        ranked = sorted((dist(ball['xy'], p['xy']), i) for i, p in enumerate(players))
        d, i = ranked[0]
        if d <= 2.5 and all(players[j]['team'] == players[i]['team'] or gap-d >= .75
                            for gap, j in ranked[1:]):
            owner = players[i]['team']
    teams = {t: [p['xy'] for p in players if p['team'] == t] for t in TEAMS}
    shape = {}
    for team, points in teams.items():
        if len(points) < 3:
            continue
        xs, ys = zip(*points)
        # Visible lines along the pitch. No guess at a full XI from a partial view.
        lines = []
        for x in sorted(xs):
            if not lines or x-fmean(lines[-1]) > 8:
                lines.append([])
            lines[-1].append(x)
        shape[team] = dict(centre=centre(points), width=round(max(ys)-min(ys), 1),
                           length=round(max(xs)-min(xs), 1), lines=[len(line) for line in lines])
    cells = set().union(*(v['cells'] for v in mapped.values()))
    control = [None]*(NX*NY)
    if len(shape) == 2:
        for i in cells:
            q = [((i % NX + .5)/NX-.5)*pitch['length'], ((i//NX+.5)/NY-.5)*pitch['width']]
            a, b = [min(dist(q, p) for p in teams[t]) for t in TEAMS]
            if abs(a-b) > 1:
                control[i] = 'home' if a < b else 'away'
    return dict(stamp=stamp, mode='pitch', pitch=pitch, players=players, sources=list(mapped),
                ball=ball, conflict=bool(balls and not agreed), owner=owner, shape=shape, control=control)


class Totals:
    """Integrate observed intervals only. Gaps and changes of run/geometry never accrue time."""
    def __init__(self):
        self.previous = None
        self.seconds = dict(home=0., away=0., unknown=0.)
        self.heat = {t: [0.]*(NX*NY) for t in TEAMS}
        self.frames = self.ball_frames = 0
        self.visible = dict(home=0, away=0, unknown=0)

    def add(self, sample):
        self.frames += 1
        self.ball_frames += int(sample['ball'] is not None)
        for p in sample['players']:
            self.visible[p['team'] or 'unknown'] += 1
        prev, self.previous = self.previous, sample
        if not prev or prev['mode'] != 'pitch' or sample['mode'] != 'pitch' or prev['epoch'] != sample['epoch']:
            return
        dt = sample['stamp']-prev['stamp']
        if not 0 < dt <= 1:
            return
        self.seconds[prev['owner'] or 'unknown'] += dt
        for p in prev['players']:
            if p['team'] in TEAMS:
                x, y = p['xy']
                col = min(NX-1, max(0, int((x/prev['pitch']['length']+.5)*NX)))
                row = min(NY-1, max(0, int((y/prev['pitch']['width']+.5)*NY)))
                self.heat[p['team']][row*NX+col] += dt

    def report(self):
        return dict(frames=self.frames, ball_frames=self.ball_frames,
                    mean_visible={k: round(v/max(1, self.frames), 1) for k, v in self.visible.items()},
                    seconds={k: round(v, 2) for k, v in self.seconds.items()},
                    heat={k: [round(x, 2) for x in v] for k, v in self.heat.items()})
