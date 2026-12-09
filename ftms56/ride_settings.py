"""Shared file contract between management GUI and optional Ride gateway."""
import json
import os
from pathlib import Path
import tempfile
import time

MODES = ('controls', 'combined')


def load_mode(path):
    if not path or not Path(path).expanduser().exists(): return 'controls'
    value = json.loads(Path(path).expanduser().read_text())
    if not isinstance(value,dict) or set(value)!={'mode'} or value['mode'] not in MODES:
        raise ValueError('Ride mode must be controls or combined')
    return value['mode']


def snapshot(config_path, status_path):
    result = dict(configured=bool(config_path), mode=load_mode(config_path), available=False,
                  clients=0, trainer_connected=False)
    if status_path:
        try:
            status = json.loads(Path(status_path).expanduser().read_text())
            if 0 <= time.time()-status['updated'] < 5:
                result.update(status); result['available']=True
        except (OSError,ValueError,KeyError,TypeError): pass
    result['requested_mode'] = load_mode(config_path)
    return result


def save_mode(config_path, status_path, mode):
    if mode not in MODES: raise ValueError('Choose controls or combined')
    if not config_path: raise ValueError('Ride gateway management is not configured')
    status = snapshot(config_path,status_path)
    if not status['available']: raise RuntimeError('Ride gateway is not running')
    if status['clients']: raise RuntimeError('Disconnect KICKR BIKE PRO in Zwift before changing its services')
    path=Path(config_path).expanduser();path.parent.mkdir(parents=True,exist_ok=True)
    temporary=None
    try:
        with tempfile.NamedTemporaryFile('w',dir=path.parent,delete=False) as f:
            temporary=Path(f.name);json.dump(dict(mode=mode),f);f.write('\n')
        os.chmod(temporary,0o600);temporary.replace(path)
    finally:
        if temporary:temporary.unlink(missing_ok=True)
    return snapshot(config_path,status_path)
