"""Shared advertisement choices for the bridge and independent DIRCON services."""
import json
import os
from pathlib import Path

PATH = Path('~/.config/ftms56/virtual-devices.json').expanduser()
TRAINERS = ('kickr5', 'kickr6', 'bike_pro')
OTHERS = ('power', 'hrm', 'moxy', 'sterzo', 'play_left', 'play_right')


def read():
    if not PATH.exists():
        return dict(trainer=None, **{k: True for k in OTHERS})
    return validate(json.loads(PATH.read_text()))


def validate(value):
    if not isinstance(value, dict) or set(value) != {'trainer', *OTHERS}:
        raise ValueError('Expected a trainer choice and all virtual device switches')
    if value['trainer'] not in TRAINERS or any(type(value[k]) is not bool for k in OTHERS):
        raise ValueError('Invalid virtual device choice')
    return value


def save(value):
    value = validate(value)
    PATH.parent.mkdir(parents=True, exist_ok=True)
    temp = PATH.with_suffix('.tmp')
    temp.write_text(json.dumps(value, indent=2)+'\n')
    os.replace(temp, PATH)
    return value


def allowed(key):
    state = read()
    if key in TRAINERS:
        return state['trainer'] is None or state['trainer'] == key
    return state.get(key, True)


def advertisement_key(name, txt):
    fields = dict(x.split('=', 1) for x in txt if '=' in x)
    serial = fields.get('serial-number', '')
    if serial == '244700181': return 'bike_pro'
    for token, key in (('-sterzo-', 'sterzo'), ('-play-left-', 'play_left'),
                       ('-play-right-', 'play_right'), ('-power-', 'power'),
                       ('-hrm-', 'hrm'), ('-moxy-', 'moxy')):
        if token in serial: return key
    return None
