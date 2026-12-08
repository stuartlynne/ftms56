import asyncio
import json
import os
import sys
import time
from types import SimpleNamespace

import pytest
pytest.importorskip('bleak')
from bleak import BleakClient
from bleak.backends.device import BLEDevice
from ftms56.play_scanner import ScannerProcess,decode_device,device_record,scan

ADDRESS='F4:63:0E:01:3F:90'
PATH='/org/bluez/hci0/dev_F4_63_0E_01_3F_90'


def record():
    return dict(address=ADDRESS,name='Zwift Play',path=PATH,manufacturer='033f90',rssi=-66,seen=time.monotonic())


def test_json_round_trip_keeps_backend_path_and_client_skips_implicit_scan(monkeypatch):
    import bleak.backends.bluezdbus.client as backend
    device=BLEDevice(ADDRESS,'Zwift Play',{'path':PATH})
    row=device_record(device,SimpleNamespace(manufacturer_data={2378:b'\x03\x3f\x90'},rssi=-66),'hci0')
    result,adv=decode_device(json.loads(json.dumps(row)),'hci0',{ADDRESS})
    assert result.details['path']==PATH and adv.manufacturer_data=={2378:b'\x03\x3f\x90'}
    client=BleakClient(result,bluez={'adapter':'hci0'})
    assert client._backend._device_path==PATH
    class ReachedManager(Exception):pass
    async def manager():raise ReachedManager
    async def unexpected(*args,**kwargs):raise AssertionError('Client attempted implicit scanning')
    monkeypatch.setattr(backend,'get_global_bluez_manager',manager)
    monkeypatch.setattr(backend.BleakScanner,'find_device_by_address',unexpected)
    monkeypatch.setattr(backend.BlueZFeatures,'checked_bluez_version',True)
    monkeypatch.setattr(backend.BlueZFeatures,'supported_version',True)
    with pytest.raises(ReachedManager):asyncio.run(client.connect())


def test_wrong_adapter_address_and_stale_advertisements_are_rejected():
    row=record();row['path']=PATH.replace('hci0','hci2')
    with pytest.raises(ValueError):decode_device(row,'hci0',{ADDRESS})
    with pytest.raises(ValueError):decode_device(record(),'hci0',{'E9:14:30:9F:80:2E'})
    row=record();row['seen']-=10
    assert decode_device(row,'hci0',{ADDRESS}) is None


def test_scanner_cycles_without_a_client_and_streams_advertisements(monkeypatch):
    import ftms56.play_scanner as module
    stop=asyncio.Event();starts=[];stops=[];rows=[]
    class Scanner:
        def __init__(self,callback,**kwargs):self.callback=callback
        async def __aenter__(self):
            starts.append(1)
            self.callback(BLEDevice(ADDRESS,'Zwift Play',{'path':PATH}),
                          SimpleNamespace(manufacturer_data={2378:b'\x03\x3f\x90'},rssi=-66))
            if len(starts)==3:stop.set()
            return self
        async def __aexit__(self,*args):stops.append(1)
    monkeypatch.setitem(sys.modules,'bleak',SimpleNamespace(BleakScanner=Scanner))
    monkeypatch.setattr(module,'SCAN_SECONDS',.01)
    asyncio.run(scan('hci0',{ADDRESS},stop,rows.append))
    assert len(starts)==len(stops)==3
    assert any('advertisement' in row for row in rows)
    assert max(row.get('cycles',0) for row in rows)==3


def test_real_child_ipc_and_cancel_reaps_process():
    async def run():
        scanner=ScannerProcess();seen=[]
        source='import json,sys,time\nprint(json.dumps({"advertisement":'+repr(record())+'}),flush=True)\nsys.stdin.read()'
        task=asyncio.create_task(scanner.run('hci0',{ADDRESS},lambda *x:seen.append(x),
                [sys.executable,'-u','-c',source]))
        for _ in range(100):
            if seen:break
            await asyncio.sleep(.01)
        assert seen and isinstance(seen[0][0],BLEDevice)
        child=scanner.process
        assert child.pid!=os.getpid() and child.returncode is None
        task.cancel()
        with pytest.raises(asyncio.CancelledError):await task
        assert child.returncode is not None and scanner.process is None
    asyncio.run(run())


def test_silent_child_is_reaped_and_can_be_restarted():
    async def run():
        scanner=ScannerProcess();scanner.heartbeat_timeout=.1
        with pytest.raises(asyncio.TimeoutError):
            await scanner.run('hci0',{ADDRESS},lambda *_:None,
                              [sys.executable,'-c','import time; time.sleep(10)'])
        assert scanner.process is None and scanner.restarts==1
        assert 'TimeoutError' in scanner.error
        with pytest.raises(RuntimeError,match='Scanner process exited'):
            await scanner.run('hci0',{ADDRESS},lambda *_:None,[sys.executable,'-c','pass'])
        assert scanner.process is None and scanner.restarts==2
    asyncio.run(run())


def test_real_scanner_child_exits_on_parent_pipe_eof():
    async def run():
        source='''import sys,types,runpy
class Scanner:
 def __init__(self,*args,**kwargs):pass
 async def __aenter__(self):return self
 async def __aexit__(self,*args):pass
sys.modules['bleak']=types.SimpleNamespace(BleakScanner=Scanner)
sys.argv=['ftms56.play_scanner','hci0','F4:63:0E:01:3F:90']
runpy.run_module('ftms56.play_scanner',run_name='__main__')
'''
        child=await asyncio.create_subprocess_exec(sys.executable,'-u','-c',source,
                stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.PIPE)
        try:
            while True:
                row=json.loads(await asyncio.wait_for(child.stdout.readline(),2))
                if row.get('active'):break
            child.stdin.close()
            assert await asyncio.wait_for(child.wait(),2)==0
        finally:
            if child.returncode is None:child.kill();await child.wait()
    asyncio.run(run())
