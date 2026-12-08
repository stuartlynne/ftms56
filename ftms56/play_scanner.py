"""Isolated Linux Play discovery; no BLE connections are made in this process."""
import asyncio
import json
import math
import re
import signal
import sys
import time
from types import SimpleNamespace

COMPANY=2378
SCAN_SECONDS=8


def device_record(device,advertisement,adapter):
    """Only plain data crosses IPC; keep the actual BlueZ path, not a guessed one."""
    payload=advertisement.manufacturer_data.get(COMPANY,b'')
    if not payload or payload[0] not in (2,3):return None
    return dict(address=device.address.upper(),name=device.name,path=device.details['path'],
                manufacturer=bytes(payload).hex(),rssi=advertisement.rssi,seen=time.monotonic())


def decode_device(row,adapter,addresses):
    from bleak.backends.device import BLEDevice
    address=row['address']
    if address not in addresses:raise ValueError('Unexpected scanner address')
    path='/org/bluez/'+adapter+'/dev_'+address.replace(':','_')
    if row['path']!=path:raise ValueError('Scanner device belongs to a different adapter/address')
    name=row.get('name')
    if name is not None and (not isinstance(name,str) or len(name)>256):raise ValueError('Invalid device name')
    payload=bytes.fromhex(row['manufacturer'])
    if not payload or payload[0] not in (2,3) or len(payload)>256:raise ValueError('Invalid Play advertisement')
    rssi=row['rssi'];seen=row['seen']
    if type(rssi) is not int or not -127<=rssi<=20:raise ValueError('Invalid RSSI')
    if type(seen) not in (int,float) or not math.isfinite(seen):raise ValueError('Invalid advertisement time')
    age=time.monotonic()-seen
    if age>5 or age<-.1:return None
    # Bleak 3.x uses details.path to skip implicit discovery. Adapter and Alias
    # are the only device properties its client accesses from details.props.
    device=BLEDevice(address,name,dict(path=path,props=dict(Adapter='/org/bluez/'+adapter,Alias=name or address)))
    return device,SimpleNamespace(manufacturer_data={COMPANY:payload},rssi=rssi)


class ScannerProcess:
    """One supervised child session, independent of connected GATT clients."""
    heartbeat_timeout=6
    cycle_timeout=30

    def __init__(self):
        self.process=None;self.pid=None;self.adapter=None;self.active=False
        self.cycles=0;self.advertisements=0;self.received=0;self.restarts=0
        self.updated=None;self.last_advertisement=None;self.error=None

    def status(self):
        now=time.monotonic()
        return dict(pid=self.pid,adapter=self.adapter,active=self.active,cycles=self.cycles,
                    advertisements=self.advertisements,received=self.received,restarts=self.restarts,
                    heartbeat_age_s=None if self.updated is None else round(now-self.updated,1),
                    advertisement_age_s=None if self.last_advertisement is None else round(now-self.last_advertisement,1),
                    error=self.error)

    async def run(self,adapter,addresses,seen,command=None):
        addresses={a.upper() for a in addresses}
        if not re.fullmatch(r'hci\d+',adapter):raise ValueError('Invalid scanner adapter')
        if not addresses or any(not re.fullmatch(r'(?:[0-9A-F]{2}:){5}[0-9A-F]{2}',a) for a in addresses):
            raise ValueError('Invalid scanner addresses')
        self.adapter=adapter;self.error=None;self.active=False;self.cycles=0;self.advertisements=0
        self.updated=None;self.last_advertisement=None
        args=command or [sys.executable,'-m','ftms56.play_scanner',adapter,*sorted(addresses)]
        try:
            self.process=await asyncio.create_subprocess_exec(*args,stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,limit=16384)
            self.pid=self.process.pid
            cycle_time=time.monotonic()
            while True:
                line=await asyncio.wait_for(self.process.stdout.readline(),self.heartbeat_timeout)
                if not line:raise RuntimeError('Scanner process exited')
                row=json.loads(line)
                if not isinstance(row,dict):raise ValueError('Invalid scanner message')
                if 'error' in row:raise RuntimeError('Scanner: '+str(row['error']))
                if 'advertisement' in row:
                    result=decode_device(row['advertisement'],adapter,addresses)
                    if result is not None:
                        self.received+=1;self.last_advertisement=time.monotonic()
                        seen(*result)
                elif set(row)=={'active','cycles','advertisements'}:
                    if type(row['active']) is not bool or any(type(row[k]) is not int or row[k]<0 for k in ('cycles','advertisements')):
                        raise ValueError('Invalid scanner heartbeat')
                    if row['cycles']!=self.cycles:cycle_time=time.monotonic()
                    if time.monotonic()-cycle_time>self.cycle_timeout:raise TimeoutError('Scanner cycle stalled')
                    self.active=row['active'];self.cycles=row['cycles'];self.advertisements=row['advertisements']
                else:raise ValueError('Unknown scanner message')
                self.updated=time.monotonic()
        except asyncio.CancelledError:raise
        except Exception as exc:
            self.error=f'{type(exc).__name__}: {exc}';self.restarts+=1
            raise
        finally:
            await self.close()

    async def close(self):
        process=self.process
        try:
            if process:
                if process.stdin:process.stdin.close()
                if process.returncode is None:
                    try:process.terminate()
                    except ProcessLookupError:pass
                try:await asyncio.wait_for(process.wait(),3)
                except asyncio.TimeoutError:
                    try:process.kill()
                    except ProcessLookupError:pass
                    await process.wait()
        finally:
            self.process=None;self.pid=None;self.active=False


async def scan(adapter,addresses,stop,emit):
    from bleak import BleakScanner
    counts=dict(active=False,cycles=0,advertisements=0)
    last_sent={}
    def found(device,adv):
        counts['advertisements']+=1
        address=device.address.upper()
        now=time.monotonic()
        if address not in addresses or now-last_sent.get(address,float('-inf'))<.25:return
        row=device_record(device,adv,adapter)
        if row is not None:
            emit({'advertisement':row});last_sent[address]=now
    async def heartbeat():
        while not stop.is_set():
            emit(dict(counts));await asyncio.sleep(1)
    task=asyncio.create_task(heartbeat())
    try:
        while not stop.is_set():
            async with BleakScanner(found,bluez={'adapter':adapter}):
                counts['active']=True;counts['cycles']+=1;emit(dict(counts))
                try:await asyncio.wait_for(stop.wait(),SCAN_SECONDS)
                except asyncio.TimeoutError:pass
            counts['active']=False
            await asyncio.sleep(0)
    finally:
        task.cancel();await asyncio.gather(task,return_exceptions=True)


async def main(adapter,addresses):
    stop=asyncio.Event()
    loop=asyncio.get_running_loop()
    for sig in (signal.SIGTERM,signal.SIGINT):loop.add_signal_handler(sig,stop.set)
    # EOF also stops discovery if the owning proxy dies; no orphan scanner.
    reader=asyncio.StreamReader()
    transport,_=await loop.connect_read_pipe(lambda:asyncio.StreamReaderProtocol(reader),sys.stdin.buffer)
    async def parent_lifetime():
        await reader.read();stop.set()
    watcher=asyncio.create_task(parent_lifetime())
    try:await scan(adapter,set(addresses),stop,lambda row:print(json.dumps(row),flush=True))
    finally:
        watcher.cancel();await asyncio.gather(watcher,return_exceptions=True);transport.close()


if __name__=='__main__':
    try:asyncio.run(main(sys.argv[1],sys.argv[2:]))
    except Exception as exc:
        print(json.dumps({'error':f'{type(exc).__name__}: {exc}'}),flush=True)
        sys.exit(1)
