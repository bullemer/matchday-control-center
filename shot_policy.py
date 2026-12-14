"""Slot-level camera permissions and preferred coverage. Hardware settings stay local."""
DEFAULT = dict(selection='suggest', zone='role', approach_m=8, zoom='operator', max_zoom=10,
               tracking='local', remote_motion=False)


def policy(data, role, previous=None):
    if not isinstance(data, dict) or set(data) - set(DEFAULT):
        raise ValueError('Unknown shot policy field')
    values = {**DEFAULT, **(previous or {}), **data}
    for key, allowed in [('selection', ('manual', 'suggest', 'auto')),
                         ('zone', ('role', 'pitch', 'left_penalty_area', 'right_penalty_area')),
                         ('zoom', ('operator', 'locked', 'limited')),
                         ('tracking', ('local', 'required', 'stationary'))]:
        if values[key] not in allowed:
            raise ValueError('Invalid ' + key + ' policy')
    for key, lo, hi in [('approach_m', 0, 25), ('max_zoom', .5, 20)]:
        value = values[key]
        if type(value) not in (int, float) or not lo <= value <= hi:
            raise ValueError(f'{key} must be between {lo} and {hi}')
    if values['remote_motion'] is not False:
        raise ValueError('Automatic motor control is unavailable')
    if role in ('close_up', 'mobile'):
        if data.get('selection', 'manual') != 'manual':
            raise ValueError('Close-up and mobile cameras require manual cuts')
        values['selection'] = 'manual'
    if role == 'unassigned' and values['selection'] == 'auto':
        raise ValueError('Choose a shot role before allowing automatic cuts')
    return values


def restriction(policy, report):
    control = report.get('control') or {}
    if policy['tracking'] == 'required' and not (control.get('tracking') and control.get('gimbal') == 'ready'):
        return 'Waiting for confirmed tracking'
    if policy['tracking'] == 'stationary' and control.get('tracking'):
        return 'Stop tracking before using this fixed shot'
    if policy['zoom'] == 'limited' and (report.get('zoom') or 0) > policy['max_zoom'] + .01:
        return 'Zoom exceeds the slot limit'
    return ''


def zone_for(role, policy):
    if policy['zone'] != 'role':
        return policy['zone']
    return {'left_goal': 'left_penalty_area', 'right_goal': 'right_penalty_area'}.get(role, 'pitch')


def covers(zone, pos, pitch, approach):
    if zone == 'pitch':
        return True
    x, y = pos
    distance = pitch['length']/2 + (x if zone == 'left_penalty_area' else -x)
    return distance <= pitch['box_depth']+approach and abs(y) <= pitch['box_width']/2+approach
