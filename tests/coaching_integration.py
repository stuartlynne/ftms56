"""Opt-in control-plane test against local Wrangler; no trainer or samples.

Run from repo root: PYTHONPATH=. python tests/coaching_integration.py
Supply COACH_REGISTRATION_TOKEN in the environment, never on the command line.
"""
import os
from pathlib import Path
import tempfile
import time

from ftms56.coach.directory import Directory
from ftms56.coach.link import CoachLink
from ftms56.coach.store import Store
from ftms56.remote_client import RemoteClients
from ftms56 import remote_protocol as protocol


def wait(predicate, description, timeout=35):
    end=time.monotonic()+timeout
    while time.monotonic()<end:
        if predicate():return
        time.sleep(.1)
    raise AssertionError(description)


def main():
    directory=os.environ.get("FTMS56_TEST_DIRECTORY","http://127.0.0.1:8787")
    with tempfile.TemporaryDirectory(prefix="ftms56-links-") as folder:
        root=Path(folder);token=root/'token';token.write_text(os.environ['COACH_REGISTRATION_TOKEN']);token.chmod(0o600)
        stores=[];links=[];codes=[];client=None
        try:
            for i in range(2):
                store=Store(root/f'coach{i}');Directory(directory,token).register(store)
                code=store.add_client('Synthetic client');stores.append(store)
                codes.append(store.snapshot()['coach']['code']+'-'+code)
                link=CoachLink(store,directory);link.start();links.append(link)
            wait(lambda:all(link.snapshot()['ok'] for link in links),'Coaches did not connect')
            client=RemoteClients(root/'client.json',directory)
            for code in codes:client.action({'action':'add','code':code})
            wait(lambda:all(link.snapshot()['pending'] for link in links),'New devices were not offered for approval')
            assert not any(c['ok'] for c in client.snapshot()['connections'])
            for link in links:link.approve(link.snapshot()['pending'][0]['connection_id'])
            wait(lambda:all(c['ok'] for c in client.snapshot()['connections']),'Both destinations did not confirm heartbeats')
            wait(lambda:all(link.snapshot()['clients'][0]['ok'] for link in links),'Coach did not confirm round trip')
            sample = {"schema":1,"time":"2026-12-08T22:00:00+00:00","devices":{
                "ftms":{"power_w":250,"cadence_rpm":90,"speed_mps":10},
                "vshifters":{"gear":8,"label":"8","ratio":1.68,"gear_range":"Mixed Terrain"}}}
            for _ in range(4):client.spool.publish(codes,sample)
            wait(lambda:all(sum(r['event_count'] for r in store.snapshot()['streams'])==4 for store in stores),'Encrypted samples were not durably recorded')
            wait(lambda:client.spool.snapshot()['queued_samples']==0,'Durable ACK did not drain spool')
            # Archived samples must not remain on the live display after capture stops.
            wait(lambda:all(link.snapshot()['clients'][0]['live'] is None for link in links),'Stale live telemetry retained')
            # Wrong coach private key cannot evict the current owner.
            identity=protocol.new_identity();coach_code=codes[0].split('-')[0]
            route=protocol.resolve(directory,coach_code)
            with protocol.connect(route['relay']+'/v1/coach/'+coach_code) as ws:
                try:protocol.authenticate(ws,'coach',coach_code,identity)
                except ValueError:pass
                else:raise AssertionError('Wrong owner was accepted')
            assert links[0].snapshot()['ok']
            # Stop one coach. Its peer loses OK, while the other remains healthy.
            links[0].stop.set();links[0].join(5)
            wait(lambda:not client.snapshot()['connections'][0]['ok'],'Offline coach stayed OK',10)
            assert client.snapshot()['connections'][1]['ok']
            for _ in range(3):client.spool.publish(codes,sample)
            wait(lambda:sum(r['event_count'] for r in stores[1].snapshot()['streams'])==7,'Second coach stopped receiving')
            links[0]=CoachLink(stores[0],directory);links[0].start()
            wait(lambda:all(c['ok'] for c in client.snapshot()['connections']),'Known keys did not reconnect automatically')
            wait(lambda:sum(r['event_count'] for r in stores[0].snapshot()['streams'])==7,'Offline samples did not replay')
            assert not links[0].snapshot()['pending']
            # Roster disabling terminates an established peer.
            stores[0].set_active(codes[0].split('-')[1],False)
            wait(lambda:not client.snapshot()['connections'][0]['ok'],'Disabled client stayed OK',10)
            assert client.snapshot()['connections'][1]['ok']
            stores[0].set_active(codes[0].split('-')[1],True)
            wait(lambda:all(c['ok'] for c in client.snapshot()['connections']),'Re-enabled client did not reconnect')
            client.close();client=None
            wait(lambda:all(not link.snapshot()['clients'] for link in links),'Old client sockets did not close',10)
            client=RemoteClients(root/'client.json',directory)
            wait(lambda:all(c['ok'] for c in client.snapshot()['connections']),'Client restart did not retain keys and selections')
            print('PASS: two coaches, approval, signed round-trip heartbeats, owner rejection, offline isolation, automatic reconnect, disable/re-enable, client restart, encrypted samples, durable ACK/replay and stale live readings.',flush=True)
        finally:
            if client:client.close()
            for link in links:link.stop.set()
            for link in links:link.join(5)


if __name__=='__main__':main()
