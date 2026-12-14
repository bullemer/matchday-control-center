"""Ground-plane estimates from one aligned group. Coordinates are pitch metres."""
from math import dist, hypot
from statistics import median
import shot_policy


class Play:
    def __init__(self):
        self.last = None
        self.velocity = (0., 0.)

    def update(self, t, sightings, feet):
        dt = t - self.last[0] if self.last else float('inf')
        if dt <= 0 or dt > 1.5:
            self.last = None
            self.velocity = (0., 0.)
        previous = self.last[1] if self.last else None
        expected = [x + v*min(dt, .3) for x, v in zip(previous, self.velocity)] if previous else None
        groups = []
        for _, x, y, _ in sightings:
            votes = {}
            for cam, a, b, conf in sightings:
                if dist((x, y), (a, b)) <= 3 and conf > votes.get(cam, (0, 0, 0))[2]:
                    votes[cam] = a, b, conf
            if not votes:
                continue
            weight = sum(v[2] for v in votes.values())
            pos = [sum(v[i]*v[2] for v in votes.values())/weight for i in (0, 1)]
            if previous and dist(pos, previous) > 3 + dt*40:
                continue
            error = dist(pos, expected) if expected else 0
            groups.append((len(votes) + weight/len(votes) - min(.9, error/12), pos, votes))
        if not groups:
            if previous and dt <= .3:
                return dict(kind='prediction', xy=expected, age=dt, uncertainty_m=3+dt*20)
            nearby = [p for p in feet if previous and dist(previous, p) < 12]
            if len(nearby) >= 3:
                return dict(kind='players', xy=[median(q) for q in zip(*nearby)], age=dt, uncertainty_m=12)
            return dict(kind='unknown')
        score, pos, votes = max(groups, key=lambda g: g[0])
        alternate = max((g for g in groups if dist(g[1], pos) > 6), default=None, key=lambda g: g[0])
        if alternate and score-alternate[0] < .45:
            return dict(kind='conflict', hypotheses=[pos, alternate[1]])
        reliable = len(votes) > 1
        velocity = (0., 0.)
        if reliable and previous and self.last[2] and .03 <= dt <= .5:
            raw = [(a-b)/dt for a, b in zip(pos, previous)]
            if hypot(*raw) <= 40:
                velocity = [round(.7*v+.3*u, 2) for v, u in zip(raw, self.velocity)]
        self.last, self.velocity = (t, pos, reliable), velocity
        conf = sum(v[2] for v in votes.values())/len(votes)
        return dict(kind='measured' if reliable else 'single', xy=pos, contributors=sorted(votes),
                    confidence=round(conf, 3), velocity=velocity,
                    forecast=[x+.5*v for x, v in zip(pos, velocity)] if reliable else None,
                    uncertainty_m=round((1 if reliable else 4)+max(dist(v[:2], pos) for v in votes.values()), 2))


def rank(scores, state, settings, pitch, automatic=False, plain=False):
    play = state.get('play') or {}
    # Roles and coverage need the play estimate of the synchronised program. Without it the
    # plain picture scores stand: only manual-only slots are left out.
    live = bool(play.get('kind'))
    reasons, ranked = {}, {}
    for c, score in scores.items():
        info = settings.get(c)
        if not info:
            ranked[c] = score
            continue
        role, policy = info['shot_role'], info['shot_policy']
        if policy['selection'] == 'manual':
            continue
        # plain: the fast program cuts between moving cameras, which have no place on the pitch.
        if plain or (not live and not automatic):
            ranked[c], reasons[c] = score, 'Picture and action score'
            continue
        zone = shot_policy.zone_for(role, policy)
        row = state['cams'][c]
        confirmed = (play.get('kind') == 'measured' and play['confidence'] >= .35
                     and (not automatic or len(set(play['contributors']).intersection(scores)) >= 2))
        seen = (row.get('ball') or {}).get('seen')
        reason = 'Picture and action score'
        if zone != 'pitch' or role in ('left_goal', 'right_goal'):
            if not confirmed or not seen or c not in play['contributors'] or not row.get('framed'):
                continue
            if not shot_policy.covers(zone, play['xy'], pitch, policy['approach_m']):
                continue
            if not shot_policy.covers(zone, play['forecast'], pitch, policy['approach_m']):
                continue
            score += 18
            reason = 'Play in coverage · ball confirmed in view'
        elif role == 'tactical' and not confirmed:
            score += 15
            reason = 'Wide coverage · uncertain ball'
        elif automatic and (not confirmed or not seen or c not in play['contributors'] or not row.get('framed')):
            continue
        elif role == 'main' and seen:
            score += 6
            reason = 'Main view · ball visible'
        ranked[c], reasons[c] = score, reason
    return ranked, reasons
