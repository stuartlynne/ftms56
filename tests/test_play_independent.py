"""Independent BLE sessions, physical reconnection and virtual-only pairing."""
import asyncio
import sys
from types import SimpleNamespace

import pytest
pytest.importorskip('cryptography')

from ftms56.play_proxy import Side,Worker,ASYNC,RX,TX,EXTRA,BATTERY,SERVICE,virtual_profile
from ftms56.play_protocol import Endpoint,neutral_buttons
from ftms56.play_lifecycle import HardwareState as H,VirtualState as V
from ftms56.protocol import bluetooth_uuid
from ftms56.zwift import fields,uint_field,bytes_field
from uuid import UUID


class Char:
    def __init__(self,uuid,flags,value=b''):
        self.uuid,self.flags,self.value=uuid,flags,value
        self.notifying='notify' in flags or 'indicate' in flags
        self.messages=[]
    def publish(self,value):
        self.value=bytes(value);self.messages.append(self.value)


def setup_side(shift_field=7):
    cfg={'central_adapter':'AA:BB:CC:DD:EE:01','hardware_enabled':False,'swap':False,
         'shift_field':shift_field,'threshold':30,
         'left':{'physical':'AA:BB:CC:DD:EE:02','adapter':'AA:BB:CC:DD:EE:03'},
         'right':{'physical':'AA:BB:CC:DD:EE:04','adapter':'AA:BB:CC:DD:EE:05'}}
    worker=Worker(cfg)
    side=Side(worker,'left',{'adapter':'hci1','address':cfg['left']['adapter']})
    worker.sides={'left':side}
    chars={uuid:Char(uuid,flags,value) for service,rows in virtual_profile(side) for uuid,flags,value in rows}
    side.application=SimpleNamespace(chars=chars,advertising=True)
    side.set_virtual('advertise')
    return worker,side,chars


async def pair_virtual(side,chars):
    host=Endpoint();side.connected('/org/bluez/hci1/dev_host',True)
    await side.write(RX,host.hello())
    host.accept_device(chars[TX].value)
    return host


def test_virtual_handshake_reads_commands_and_neutral_input_without_any_hardware():
    async def run():
        worker,side,chars=setup_side()
        host=await pair_virtual(side,chars)
        assert side.active and side.virtual_state.state==V.ACTIVE
        assert side.hardware_state.state==H.DISABLED and side.client is None
        assert host.decrypt(chars[ASYNC].value)==neutral_buttons('left')
        side.publish_plain(ASYNC,b'\x15')
        assert host.decrypt(chars[ASYNC].value)==b'\x15'
        await side.write(RX,host.encrypt(b'\x12feedback'))
        assert side.stats['commands_without_hardware']==1
        assert await side.read(BATTERY)==b'\0' and side.battery is None
        assert await side.read(TX)
        assert side.active  # Absence of hardware cannot reject the virtual write.
    asyncio.run(run())


def test_hardware_disable_drop_reconnect_preserves_virtual_key_counter_and_connection(monkeypatch):
    async def run():
        worker,side,chars=setup_side()
        host=await pair_virtual(side,chars)
        virtual_key=side.virtual_crypto
        ready=asyncio.Event();instances=[]
        original_transition=side.set_hardware
        def state(event):
            original_transition(event)
            if event=='active':ready.set()
        side.set_hardware=state
        async def central():return {'adapter':'hci0'}
        worker.resolve_central=central
        side.last_device=SimpleNamespace(address=side.address)
        class Client:
            def __init__(self,device,disconnected_callback,**kwargs):
                self.is_connected=False;self.callback=disconnected_callback;self.notifications={}
                self.peer=Endpoint();instances.append(self)
                self.services=[SimpleNamespace(characteristics=[
                    SimpleNamespace(uuid=u,properties=flags) for u,flags in
                    [(ASYNC,['notify']),(RX,['write-without-response']),(TX,['read','indicate']),
                     (EXTRA,['read','write','indicate']),(BATTERY,['read','notify'])]])]
                self.commands=[]
            async def connect(self):self.is_connected=True
            async def disconnect(self):self.is_connected=False
            async def read_gatt_char(self,uuid):
                return b'\x2d' if uuid==BATTERY else b'1.3.1'
            async def start_notify(self,uuid,callback):self.notifications[uuid]=callback
            async def write_gatt_char(self,uuid,value,response=False):
                if value.startswith(b'RideOn'):
                    reply=self.peer.accept_host(value)
                    self.notifications[TX](None,reply)
                else:self.commands.append(self.peer.decrypt(value))
        monkeypatch.setitem(sys.modules,'bleak',SimpleNamespace(BleakClient=Client))
        await worker.set_hardware_enabled(True)
        await asyncio.wait_for(ready.wait(),1)
        assert side.hardware_active
        await side.write(RX,host.encrypt(b'\x12haptic'))
        assert instances[0].commands==[b'\x12haptic']
        # Changing every delay repeatedly cannot tear down either session.
        original_task=side.hardware_task
        for delay in (500,375,250,125,750,100,75,50)*2:
            await worker.control({'action':'repeat-delay','delay_ms':delay})
            assert worker.hardware_enabled and side.hardware_active
            assert side.hardware_task is original_task and not original_task.done()
            assert side.virtual_crypto is virtual_key and side.active
        assert len(instances)==1
        old_hw_key=side.hardware_crypto;old_virtual_count=virtual_key.counter
        ready.clear()
        instances[0].is_connected=False;instances[0].callback(instances[0])
        await asyncio.wait_for(ready.wait(),1)
        assert len(instances)>=2 and side.hardware_crypto is not old_hw_key
        assert side.virtual_crypto is virtual_key and side.virtual_connected and side.active
        assert virtual_key.counter>old_virtual_count  # Neutral frame uses a fresh counter.
        assert host.decrypt(chars[ASYNC].value)==neutral_buttons('left')
        # Stale notifications from the old physical generation cannot poison the new one.
        old_packets=side.stats['physical_packets']
        instances[0].notifications[ASYNC](None,b'old encrypted data')
        await asyncio.sleep(0)
        assert side.stats['physical_packets']==old_packets
        await worker.set_hardware_enabled(False)
        assert side.client is None and side.hardware_state.state==H.DISABLED
        assert side.virtual_crypto is virtual_key and side.virtual_connected and side.active
        assert host.decrypt(chars[ASYNC].value)==neutral_buttons('left')
        await side.write(RX,host.encrypt(b'\x12do not replay'))
        ready.clear();await worker.set_hardware_enabled(True)
        await asyncio.wait_for(ready.wait(),1)
        assert instances[-1].commands==[]  # No stale haptic queue is replayed.
        await worker.set_hardware_enabled(False)
    asyncio.run(run())


def test_zwift_disconnect_and_rekey_do_not_reset_physical_session():
    async def run():
        worker,side,chars=setup_side()
        await pair_virtual(side,chars)
        physical=Endpoint();physical_peer=Endpoint()
        physical.accept_device(physical_peer.accept_host(physical.hello()))
        side.hardware_crypto=physical;side.client=SimpleNamespace(is_connected=True)
        side.set_hardware('active');worker.hardware_enabled=True
        side.connected('/org/bluez/hci1/dev_host',False)
        assert side.hardware_crypto is physical and side.client.is_connected
        assert side.hardware_state.state==H.ACTIVE
        await pair_virtual(side,chars)
        assert side.hardware_crypto is physical and side.hardware_active
    asyncio.run(run())


def test_profiles_and_peripheral_startup_do_not_access_physical_clients():
    worker,side,chars=setup_side()
    assert {ASYNC,RX,TX,EXTRA,BATTERY}.issubset(chars)
    assert side.client is None
    assert virtual_profile(side)[-1][0]==SERVICE
    assert not hasattr(worker,'update_leases')  # No pair-wide lifecycle coupling.


def test_command_capture_preserves_haptics_and_excludes_handshake():
    async def run():
        worker,side,chars=setup_side()
        captured=[];forwarded=[]
        worker.trace=lambda kind,**values:captured.append((kind,values))
        async def hardware(uuid,value,encrypted=False):forwarded.append((uuid,value,encrypted))
        side.write_hardware=hardware
        host=await pair_virtual(side,chars)
        assert captured==[] and forwarded==[]
        # A known community shift pattern and a different command must both
        # survive unchanged; tracing must not yet classify/suppress either.
        commands=[bytes.fromhex('1212080a06080210001820'),
                  bytes.fromhex('1212080a06080210001860'),b'\x00\x08\x10']
        for payload in commands:await side.write(RX,host.encrypt(payload))
        assert forwarded==[(RX,payload,True) for payload in commands]
        assert [kind for kind,_ in captured]==['host-command']*3
        assert [row['payload_hex'] for _,row in captured]==[p.hex() for p in commands]
        assert all(row['side']=='left' and row['uuid']==RX for _,row in captured)
    asyncio.run(run())


def test_local_haptic_replaces_only_short_feedback_and_preserves_connection_buzz():
    from ftms56.play_haptics import SHIFT_BUZZ, LOCAL_SHIFT_BUZZ
    import time
    async def run():
        worker,side,chars=setup_side();host=await pair_virtual(side,chars)
        worker.hardware_enabled=True;side.client=SimpleNamespace(is_connected=True)
        side.hardware_crypto=SimpleNamespace(ready=True)
        forwarded=[]
        async def hardware(uuid,value,encrypted=False,deadline=None):
            forwarded.append((uuid,value,encrypted));return True
        side.write_hardware=hardware
        await worker.control({'action':'local-shift-haptics','enabled':True})
        # Preview haptic precedes the committed pulse to Zwift.
        await worker.control({'action':'shift-haptic','side':'left','key':'stale','time':time.monotonic()-1})
        assert forwarded==[]
        await worker.control({'action':'shift-haptic','side':'left','key':'left:1:1','time':time.monotonic()})
        worker.shift_event('press','left',token='left:1:1')
        await worker.control({'action':'shift-haptic','side':'left','key':'left:1:1','time':time.monotonic()})
        connection=bytes.fromhex('1212080a06080210001848')
        limit=bytes.fromhex('1212080a06080210001820')
        await side.write(RX,host.encrypt(connection))
        await side.write(RX,host.encrypt(SHIFT_BUZZ))
        await side.write(RX,host.encrypt(limit))
        assert forwarded==[(RX,p,True) for p in (LOCAL_SHIFT_BUZZ,connection,limit)]
        await worker.control({'action':'local-shift-haptics','enabled':False})
        await side.write(RX,host.encrypt(SHIFT_BUZZ))
        assert forwarded[-1]==(RX,SHIFT_BUZZ,True)
    asyncio.run(run())


def test_shared_adapter_links_cannot_claim_or_displace_gatt_host():
    from dbus_fast import Variant, DBusError
    from ftms56.play_proxy import bluez_types

    async def run():
        worker,side,chars=setup_side()
        disconnected=[]
        async def disconnect(path):disconnected.append(path)
        worker.disconnect=disconnect
        host_path='/org/bluez/hci1/dev_E8_48_B8_C8_20_00'
        meter_path='/org/bluez/hci1/dev_F5_31_08_0B_53_91'
        other_path='/org/bluez/hci1/dev_other_host'
        def link(path,value):
            worker.connection_message(SimpleNamespace(
                interface='org.freedesktop.DBus.Properties',member='PropertiesChanged',path=path,
                body=['org.bluez.Device1',{'Connected':Variant('b',value)},[]]))
        link(meter_path,True);link(host_path,True)
        assert side.host_device is None and not side.virtual_connected
        Characteristic=bluez_types()[2]
        rx=Characteristic(side,RX,'/test/service',['write-without-response'],b'')
        host=Endpoint()
        await Characteristic.WriteValue.__wrapped__(rx,host.hello(),{'device':Variant('o',host_path)})
        host.accept_device(chars[TX].value)
        assert side.host_device==host_path and side.active
        key=side.virtual_crypto
        link(meter_path,False);link(meter_path,True);link(other_path,True)
        await asyncio.sleep(0)
        assert not disconnected and side.virtual_crypto is key and side.active
        # A second actual GATT writer is still rejected without displacing Zwift.
        with pytest.raises(DBusError,match='different host'):
            await Characteristic.WriteValue.__wrapped__(rx,Endpoint().hello(),{'device':Variant('o',other_path)})
        await asyncio.sleep(0)
        assert disconnected==[other_path] and side.host_device==host_path
        link(other_path,False)
        assert side.active and side.virtual_crypto is key
        link(host_path,False)
        assert side.host_device is None and not side.active
        assert side.refresh_requested.is_set()
        # A fresh peer may claim the virtual service after the owner's disconnect.
        chars[ASYNC].notifying=True
        await Characteristic.WriteValue.__wrapped__(rx,Endpoint().hello(),{'device':Variant('o',other_path)})
        assert side.host_device==other_path and side.active and side.virtual_error is None
    asyncio.run(run())


def test_game_disconnect_refreshes_its_advertisement_without_hardware_changes():
    async def run():
        worker,side,chars=setup_side()
        await pair_virtual(side,chars)
        hardware=Endpoint();side.hardware_crypto=hardware
        side.client=SimpleNamespace(is_connected=True);side.set_hardware('active')
        side.connected('/org/bluez/hci1/dev_host',False)
        assert side.refresh_requested.is_set()
        assert side.hardware_crypto is hardware and side.client.is_connected
        assert side.hardware_state.state==H.ACTIVE
    asyncio.run(run())


def test_enabled_but_absent_hardware_waits_for_scan_without_resetting_virtual(monkeypatch):
    async def run():
        worker,side,chars=setup_side();host=await pair_virtual(side,chars)
        virtual_key=side.virtual_crypto;messages=len(chars[ASYNC].messages)
        def unexpected(*args,**kwargs):raise AssertionError('Do not start another implicit BLE scan')
        monkeypatch.setitem(sys.modules,'bleak',SimpleNamespace(BleakClient=unexpected))
        await worker.set_hardware_enabled(True)
        await asyncio.sleep(0)
        assert side.hardware_state.state==H.WAITING
        assert side.active and side.virtual_crypto is virtual_key
        await worker.set_hardware_enabled(False)
        assert side.active and len(chars[ASYNC].messages)==messages
    asyncio.run(run())


def test_swap_forwarding_neutral_release_and_mode_change_guard():
    async def run():
        worker,side,chars=setup_side()
        await worker.control({'action':'swap','enabled':True})
        host=await pair_virtual(side,chars)
        held=b'\x07'+uint_field(7,1)+uint_field(8,119)+uint_field(9,77)
        mapped=side.map_buttons(held)
        side.publish_plain(ASYNC,mapped)
        assert fields(host.decrypt(chars[ASYNC].value)[1:])=={7:0,8:0,9:77}
        assert side.status()['last_buttons']['8']==119
        assert side.status()['mapped_buttons']['7']==0
        with pytest.raises(ValueError,match='Disconnect Zwift'):
            await worker.control({'action':'swap','enabled':False})
        side.neutralize()
        assert host.decrypt(chars[ASYNC].value)==neutral_buttons('left')
        assert not side.button_mapper.pressed
        assert side.status()['mapped_buttons'] is None
        middle=b'\x07'+uint_field(7,1)+uint_field(8,49)
        assert fields(side.map_buttons(middle)[1:])[7]==1
        side.connected('/org/bluez/hci1/dev_host',False)
        await worker.control({'action':'swap','enabled':False})
        assert side.map_buttons(held)==held
    asyncio.run(run())


@pytest.mark.parametrize('delay_ms',[100,500,750])
def test_repeat_masks_live_held_frames_preserves_other_controls_and_cancels(monkeypatch,delay_ms):
    async def run():
        worker,side,chars=setup_side(shift_field=6)
        worker.swap=True;worker.hardware_enabled=True
        side.client=SimpleNamespace(is_connected=True)
        side.hardware_crypto=SimpleNamespace(ready=True)
        host=await pair_virtual(side,chars)
        clock=[0.0]
        monkeypatch.setattr(worker,'update_repeats',lambda current=None,now=None:
            Worker.update_repeats(worker,current,clock[0] if now is None else now))
        assert worker.repeat_delay_ms==100
        await worker.control({'action':'repeat-delay','delay_ms':75})
        assert worker.repeat_delay_ms==75
        await worker.control({'action':'repeat-delay','delay_ms':delay_ms})
        await worker.control({'action':'repeat','rate':5})
        extra=bytes_field(40,b'opaque')
        def frame(steer,action=0):
            return b'\x07'+uint_field(2,action)+uint_field(6,1)+uint_field(7,1)+uint_field(8,steer)+uint_field(9,50)+extra
        def send(steer,action=0):
            side.publish_plain(ASYNC,side.map_buttons(frame(steer,action)))
            return host.decrypt(chars[ASYNC].value)
        assert fields(send(119)[1:])[6]==0
        with pytest.raises(ValueError,match='Release both'):
            await worker.control({'action':'repeat','rate':6})
        with pytest.raises(ValueError,match='Release both'):
            await worker.control({'action':'repeat-delay','delay_ms':125})
        assert worker.repeat_delay_ms==delay_ms
        clock[0]=.051;worker.update_repeats()
        decoded=host.decrypt(chars[ASYNC].value)
        assert fields(decoded[1:])=={2:0,6:1,7:1,8:0,9:50,40:b'opaque'}
        assert decoded.endswith(extra)
        clock[0]=.1
        assert fields(send(121,action=1)[1:])[6]==1  # Physical notifications cannot undo synthetic release.
        clock[0]=.201+delay_ms/1000;worker.update_repeats()
        assert fields(host.decrypt(chars[ASYNC].value)[1:])[6]==0
        clock[0]=.21+delay_ms/1000
        assert fields(send(0)[1:])[6]==1
        count=len(chars[ASYNC].messages)
        clock[0]=10;worker.update_repeats()
        assert len(chars[ASYNC].messages)==count
        send(119);side.neutralize()
        count=len(chars[ASYNC].messages)
        clock[0]=20;worker.update_repeats()
        assert len(chars[ASYNC].messages)==count  # Drop/disable neutralization stops all future pulses.
        await worker.control({'action':'repeat','rate':0})
        send(119);count=len(chars[ASYNC].messages)
        clock[0]=30;worker.update_repeats()
        assert len(chars[ASYNC].messages)==count+1  # Off still publishes its timed release.
        assert fields(host.decrypt(chars[ASYNC].value)[1:])[6]==1
        clock[0]=31;worker.update_repeats()
        assert len(chars[ASYNC].messages)==count+1
        side.connected('/org/bluez/hci1/dev_host',False)
        assert side.repeater.deadline is None and side.latest_button_frame is None
    asyncio.run(run())


def test_both_paddles_suspend_repeat_and_restore_sram_chord():
    async def run():
        worker,left,lchars=setup_side(shift_field=6)
        right=Side(worker,'right',{'adapter':'hci2','address':worker.config['right']['adapter']})
        rchars={uuid:Char(uuid,flags,value) for service,rows in virtual_profile(right) for uuid,flags,value in rows}
        right.application=SimpleNamespace(chars=rchars,advertising=True)
        worker.sides['right']=right;worker.swap=True;worker.hardware_enabled=True
        for side in (left,right):
            side.client=SimpleNamespace(is_connected=True);side.hardware_crypto=SimpleNamespace(ready=True)
        host=await pair_virtual(left,lchars);await pair_virtual(right,rchars)
        worker.repeat_rate=5
        held=b'\x07'+uint_field(6,0)+uint_field(8,0)
        left.latest_button_frame=held;left.input_shift_pressed=True
        worker.update_repeats(now=0);worker.update_repeats(now=.051)
        assert not left.repeater.output
        right.latest_button_frame=held;right.input_shift_pressed=True
        worker.update_repeats(now=.1)
        assert left.repeater.output and right.repeater.output
        assert fields(host.decrypt(lchars[ASYNC].value)[1:])[6]==0
        count=len(lchars[ASYNC].messages)+len(rchars[ASYNC].messages)
        worker.update_repeats(now=10)
        assert count==len(lchars[ASYNC].messages)+len(rchars[ASYNC].messages)
        assert left.repeater.deadline is None and right.repeater.deadline is None
    asyncio.run(run())


def test_shift_ipc_only_tracks_published_rising_edges_and_chords(capsys):
    import json
    async def run():
        worker,side,chars=setup_side(shift_field=6)
        await pair_virtual(side,chars)
        capsys.readouterr()
        down=b'\x07'+uint_field(6,0)
        up=b'\x07'+uint_field(6,1)
        side.publish_plain(ASYNC,down);side.publish_plain(ASYNC,down)
        side.publish_plain(ASYNC,up);side.publish_plain(ASYNC,down)
        events=[json.loads(x)['shift_event'] for x in capsys.readouterr().out.splitlines()]
        assert len(events)==2 and all(e['kind']=='press' and e['direction']==-1 for e in events)
        side.publish_plain(ASYNC,up)
        chars[ASYNC].notifying=False
        side.publish_plain(ASYNC,down)
        assert not capsys.readouterr().out
        chars[ASYNC].notifying=True
        worker.sides['right']=SimpleNamespace(input_shift_pressed=True,active=True)
        side.publish_plain(ASYNC,down)
        event=json.loads(capsys.readouterr().out)['shift_event']
        assert event['kind']=='cancel' and event['reason']=='Both paddles held'
    asyncio.run(run())


def test_removed_device_waits_for_fresh_advertisement_instead_of_spinning(monkeypatch):
    async def run():
        worker,side,chars=setup_side();attempts=[]
        async def central():return {'adapter':'hci0'}
        worker.resolve_central=central
        stale=SimpleNamespace(address=side.address);side.last_device=stale
        class Client:
            def __init__(self,device,**kwargs):self.device=device;self.is_connected=False
            async def connect(self):
                attempts.append(self.device)
                raise RuntimeError("device 'dev_F4_63_0E_01_3F_90' not found")
            async def disconnect(self):pass
        monkeypatch.setitem(sys.modules,'bleak',SimpleNamespace(BleakClient=Client))
        await worker.set_hardware_enabled(True)
        await asyncio.sleep(.3)
        assert attempts==[stale] and side.last_device is None
        fresh=SimpleNamespace(address=side.address)
        side.seen(fresh,SimpleNamespace(manufacturer_data={2378:b'\x03'},rssi=-60))
        await asyncio.sleep(.3)
        assert attempts==[stale,fresh]
        await worker.set_hardware_enabled(False)
    asyncio.run(run())


def test_scanner_failure_does_not_reset_existing_controller_sessions(monkeypatch):
    async def run():
        worker,side,chars=setup_side();await pair_virtual(side,chars)
        virtual=side.virtual_crypto
        physical=SimpleNamespace(ready=True);side.hardware_crypto=physical
        side.client=SimpleNamespace(is_connected=True)
        async def central():return {'adapter':'hci0'}
        worker.resolve_central=central
        async def failed(*args):
            worker.stop.set()
            raise RuntimeError('scanner child failed')
        monkeypatch.setattr(worker.scanner,'run',failed)
        await worker.scan()
        assert 'scanner child failed' in worker.scanner_error
        assert side.client.is_connected and side.hardware_crypto is physical
        assert side.virtual_crypto is virtual and side.active
    asyncio.run(run())


def test_fast_release_at_two_cancels_pending_repeat_and_restores_normal_mode(monkeypatch):
    async def run():
        worker,side,chars=setup_side(shift_field=6)
        worker.swap=True;worker.hardware_enabled=True;worker.repeat_rate=6
        side.button_mapper.threshold=3;side.button_mapper.release_threshold=1
        side.client=SimpleNamespace(is_connected=True)
        side.hardware_crypto=SimpleNamespace(ready=True)
        host=await pair_virtual(side,chars)
        physical=side.hardware_crypto;virtual=side.virtual_crypto
        clock=[0.0]
        monkeypatch.setattr(worker,'update_repeats',lambda current=None,now=None:
            Worker.update_repeats(worker,current,clock[0] if now is None else now))
        def send(magnitude):
            wire=b'\x07'+uint_field(6,1)+uint_field(8,2*magnitude-1 if magnitude else 0)
            side.publish_plain(ASYNC,side.map_buttons(wire))
            return fields(host.decrypt(chars[ASYNC].value)[1:])[6]
        assert not worker.fast_release
        await worker.control({'action':'fast-release','enabled':True})
        assert side.status()['release_threshold']==2
        assert send(3)==0
        with pytest.raises(ValueError,match='Release both'):
            await worker.control({'action':'fast-release','enabled':False})
        assert worker.fast_release
        clock[0]=.02
        assert send(2)==1
        assert not side.input_shift_pressed and side.repeater.deadline is None
        count=len(chars[ASYNC].messages)
        worker.update_repeats(now=2)
        assert len(chars[ASYNC].messages)==count
        await worker.control({'action':'fast-release','enabled':False})
        assert side.status()['release_threshold']==1
        clock[0]=3
        assert send(3)==0
        clock[0]=3.02
        assert send(2)==0  # Current behavior restored.
        assert send(1)==1
        assert side.hardware_crypto is physical and side.virtual_crypto is virtual
        assert side.hardware_active and side.active
    asyncio.run(run())


def test_cap_setting_and_raw_small_button_trace(monkeypatch,capsys):
    async def run():
        worker,side,chars=setup_side(shift_field=6)
        worker.swap=True;worker.hardware_enabled=True
        side.client=SimpleNamespace(is_connected=True);side.hardware_crypto=SimpleNamespace(ready=True)
        host=await pair_virtual(side,chars)
        await worker.control({'action':'max-auto-shifts','count':2})
        assert worker.max_auto_shifts==2
        await worker.control({'action':'trace','enabled':True})
        message=b'\x07'+uint_field(6,0)+uint_field(8,0)
        side.publish_plain(ASYNC,side.map_buttons(message))
        # Original small shift button now steers; it must not become a shift.
        assert fields(host.decrypt(chars[ASYNC].value)[1:])[6]==1
        message=b'\x07'+uint_field(6,1)+uint_field(8,119)
        side.publish_plain(ASYNC,side.map_buttons(message))
        with pytest.raises(ValueError,match='Release both'):
            await worker.control({'action':'max-auto-shifts','count':5})
        rows=[__import__('json').loads(line) for line in capsys.readouterr().out.splitlines()]
        traces=[r['trace_event'] for r in rows if 'trace_event' in r]
        assert any(r['kind']=='mapped' and r['small_button']==0 and not r['pressed'] for r in traces)
        assert any(r['kind']=='output' and r['pressed'] for r in traces)
        assert any('shift_event' in r for r in rows)
    asyncio.run(run())


def test_off_masks_held_notifications_after_release_without_extra_shift_events(monkeypatch,capsys):
    async def run():
        worker,side,chars=setup_side(shift_field=6)
        worker.swap=True;worker.hardware_enabled=True;worker.repeat_rate=0
        side.client=SimpleNamespace(is_connected=True);side.hardware_crypto=SimpleNamespace(ready=True)
        host=await pair_virtual(side,chars);clock=[0.]
        monkeypatch.setattr(worker,'update_repeats',lambda current=None,now=None:
            Worker.update_repeats(worker,current,clock[0] if now is None else now))
        def send(magnitude):
            message=b'\x07'+uint_field(6,1)+uint_field(8,2*magnitude-1 if magnitude else 0)+uint_field(9,50)
            side.publish_plain(ASYNC,side.map_buttons(message))
            return fields(host.decrypt(chars[ASYNC].value)[1:])
        assert send(100)[6]==0
        clock[0]=.051;worker.update_repeats()
        assert fields(host.decrypt(chars[ASYNC].value)[1:])[6]==1
        for at in (.06,.15,.3,.5,.69,2):
            clock[0]=at
            assert send(100)=={6:1,8:0,9:50}
        assert send(0)[6]==1
        clock[0]=3;assert send(100)[6]==0
        events=[__import__('json').loads(line)['shift_event'] for line in capsys.readouterr().out.splitlines()]
        assert sum(e['kind']=='press' for e in events)==2
    asyncio.run(run())


def test_live_thresholds_update_both_sides_atomically_and_preserve_links():
    async def run():
        worker,left,chars=setup_side(shift_field=6)
        right=Side(worker,'right',{'adapter':'hci2','address':worker.config['right']['adapter']})
        worker.sides['right']=right
        worker.hardware_enabled=True
        for side in (left,right):
            side.client=SimpleNamespace(is_connected=True);side.hardware_crypto=SimpleNamespace(ready=True)
        await pair_virtual(left,chars)
        key=left.virtual_crypto;physical=left.client
        await worker.control({'action':'thresholds','press':50,'release':30})
        for side in (left,right):
            assert side.status()['press_threshold']==50
            assert side.status()['configured_release_threshold']==30
            assert side.status()['release_threshold']==30
        assert left.virtual_crypto is key and left.client is physical and left.active
        left.input_shift_pressed=True
        with pytest.raises(ValueError,match='Release both'):
            await worker.control({'action':'thresholds','press':70,'release':50})
        assert all(s.button_mapper.threshold==50 for s in (left,right))
        left.input_shift_pressed=False
        with pytest.raises(ValueError):
            await worker.control({'action':'thresholds','press':20,'release':30})
        assert all(s.button_mapper.threshold==50 for s in (left,right))
        await worker.control({'action':'fast-release','enabled':True})
        assert all(s.status()['release_threshold']==49 for s in (left,right))
        await worker.control({'action':'fast-release','enabled':False})
        assert all(s.status()['release_threshold']==30 for s in (left,right))
        await worker.control({'action':'thresholds','press':3,'release':1})
        assert all(s.button_mapper.threshold==3 for s in (left,right))
    asyncio.run(run())






@pytest.mark.parametrize('release_at,expected',[ (.721,[0,1]), (1.0,[0,1,0,1,0,1]) ])
def test_classified_shift_publishes_only_committed_50ms_taps(monkeypatch,capsys,release_at,expected):
    import json
    async def run():
        worker,side,chars=setup_side(shift_field=6)
        worker.swap=True;worker.hardware_enabled=True;worker.repeat_rate=5
        worker.repeat_delay_ms=250;worker.max_auto_shifts=3;worker.single_press_ms=750
        side.client=SimpleNamespace(is_connected=True);side.hardware_crypto=SimpleNamespace(ready=True)
        host=await pair_virtual(side,chars);clock=[0.]
        monkeypatch.setattr(worker,'update_repeats',lambda current=None,now=None:
            Worker.update_repeats(worker,current,clock[0] if now is None else now))
        def send(mag):
            side.publish_plain(ASYNC,side.map_buttons(b'\x07'+uint_field(6,1)+uint_field(8,2*mag-1 if mag else 0)+uint_field(9,77)))
        count=len(chars[ASYNC].messages);capsys.readouterr();send(100)
        for at in (.051,.451,.655):clock[0]=at;worker.update_repeats()
        assert fields(host.decrypt(chars[ASYNC].value)[1:])[6]==1  # provisional repeats stay off wire
        if release_at>.75:
            for at in (.751,.802,.853,.904):clock[0]=at;worker.update_repeats()
        clock[0]=release_at;send(0)
        values=[fields(host.decrypt(x)[1:]) for x in chars[ASYNC].messages[count:]]
        edges=[]
        for v in values:
            assert v[9]==77
            if not edges or edges[-1]!=v[6]:edges.append(v[6])
        assert edges==expected
        events=[json.loads(x)['shift_event'] for x in capsys.readouterr().out.splitlines()]
        assert len([e for e in events if e['kind']=='preview'])==3
        assert len([e for e in events if e['kind']=='press'])==len(expected)//2
        assert bool([e for e in events if e['kind']=='discard'])==(release_at<.75)
        assert not any(e['side']=='right' for e in events)  # no opposite correction on the wire
    asyncio.run(run())


def test_queued_shift_is_not_a_native_chord_when_other_paddle_is_held(capsys):
    import json
    async def run():
        worker,left,chars=setup_side(shift_field=6)
        right=Side(worker,'right',{'adapter':'hci2','address':worker.config['right']['adapter']})
        worker.sides['right']=right;worker.swap=True;worker.hardware_enabled=True
        left.client=SimpleNamespace(is_connected=True);left.hardware_crypto=SimpleNamespace(ready=True)
        await pair_virtual(left,chars)
        # A committed left shift can drain while the right paddle has started a new press.
        right.input_shift_pressed=True;right.virtual_connected=True
        right.virtual_crypto=SimpleNamespace(ready=True);right.application=left.application
        worker.commit_mode=True
        worker.commit_queue.active=dict(side='left',token='left:1:2',generated=True)
        left.latest_button_frame=neutral_buttons('left');capsys.readouterr()
        left.publish_plain(ASYNC,left.repeat_frame())
        events=[json.loads(x)['shift_event'] for x in capsys.readouterr().out.splitlines()]
        assert len(events)==1 and events[0]['kind']=='press' and events[0]['token']=='left:1:2'
    asyncio.run(run())
