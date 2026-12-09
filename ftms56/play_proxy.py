"""Opt-in Linux two-radio Play proxy, isolated from trainer control.

Run with a JSON configuration path. stdout is bounded JSON status, stdin accepts
JSON commands. Physical and virtual traffic stays inside this asyncio worker.
"""
import asyncio
import json
import signal
import sys
import time
from collections import deque
from pathlib import Path
from uuid import UUID

from .play_protocol import ButtonMapper, Endpoint, RIDEON, neutral_buttons, slices, valid_thresholds
from .play_repeat import ShiftRepeat, valid_rate, valid_delay, valid_max_shifts
from .play_commit import HeldShift, ShiftQueue, valid_single_window
from .play_scanner import ScannerProcess
from .play_haptics import ShiftHaptics, LOCAL_SHIFT_BUZZ, shift_key
from .zwift import uint_field
from .play_lifecycle import VirtualConnection, HardwareConnection
from .controllers import discover_adapters, ZWIFT_COMPANY
from .protocol import bluetooth_uuid

SUFFIX='-19ca-4651-86e5-fa29dcdd09d1'
SERVICE='00000001'+SUFFIX
ASYNC='00000002'+SUFFIX
RX='00000003'+SUFFIX
TX='00000004'+SUFFIX
EXTRA='00000006'+SUFFIX
BATTERY=str(UUID(bytes=bluetooth_uuid(0x2a19)))
ALLOWED_SERVICES={SERVICE,str(UUID(bytes=bluetooth_uuid(0x180a))),str(UUID(bytes=bluetooth_uuid(0x180f)))}


def configuration(path):
    data=json.loads(Path(path).read_text())
    if not isinstance(data,dict) or set(data)-{'central_adapter','left','right','lease_seconds','grace_seconds','hardware_enabled','swap','shift_field','threshold','release_threshold','repeat_rate','repeat_delay_ms','fast_release','max_auto_shifts','repeat_undo_ms','single_press_ms','local_shift_haptics','virtual_transport','dircon_bind','dircon_left_port','dircon_right_port'}:
        raise ValueError('Unknown Play proxy configuration fields')
    transport=data.setdefault('virtual_transport','ble')
    if transport not in ('ble','dircon'):
        raise ValueError('virtual_transport must be ble or dircon')
    import ipaddress
    ipaddress.IPv4Address(data.setdefault('dircon_bind','0.0.0.0'))
    ports=[data.setdefault('dircon_left_port',36873),data.setdefault('dircon_right_port',36874)]
    if any(type(port) is not int or not 1<=port<=65535 for port in ports) or ports[0]==ports[1]:
        raise ValueError('Play DIRCON ports must be distinct integers within 1..65535')
    for side in ('left','right'):
        row=data[side]
        if set(row)!={'physical','adapter'}:
            raise ValueError('Each Play side needs physical and adapter addresses')
        for value in row.values():
            if len(value.split(':'))!=6 or len(bytes.fromhex(value.replace(':','')))!=6:
                raise ValueError('Play configuration requires explicit Bluetooth addresses')
    if data['left']['physical'].upper()==data['right']['physical'].upper():
        raise ValueError('Left and right physical addresses must differ')
    if type(data.setdefault('hardware_enabled',False)) is not bool:
        raise ValueError('hardware_enabled must be boolean')
    if transport=='ble' and data['left']['adapter'].upper()==data['right']['adapter'].upper():
        raise ValueError('Virtual left and right require distinct adapter addresses')
    if type(data.setdefault('swap',False)) is not bool:
        raise ValueError('swap must be boolean')
    if not valid_max_shifts(data.setdefault('max_auto_shifts',5)):
        raise ValueError('Max auto-shifts must be 2, 3, 4 or 5')
    if not valid_single_window(data.setdefault('single_press_ms',0)):
        raise ValueError('Single-press window must be 0, 500, 600, 700, 750, 800, 900 or 1000 ms')
    if type(data.setdefault('fast_release',False)) is not bool:
        raise ValueError('fast_release must be boolean')
    if type(data.setdefault('local_shift_haptics',False)) is not bool:
        raise ValueError('local_shift_haptics must be boolean')
    if not valid_rate(data.setdefault('repeat_rate',0)):
        raise ValueError('Shift repeat rate must be 0 (None) or an integer from 5 to 9')
    if not valid_delay(data.setdefault('repeat_delay_ms',100)):
        raise ValueError('Repeat delay must be 50, 75, 100, 125, 250, 375, 425, 500 or 750 ms')
    if data.setdefault('shift_field',6) not in (6,7):
        raise ValueError('shift_field must be 6 or 7')
    ButtonMapper('left',shift_field=data['shift_field'],threshold=data.setdefault('threshold',30),
                 release_threshold=data.get('release_threshold'),fast_release=data['fast_release'])
    return data


class Side:
    """One physical link and one virtual link, with independent tasks and keys."""
    def __init__(self,worker,name,adapter):
        self.worker,self.name,self.adapter=worker,name,adapter
        self.address=worker.config[name]['physical'].upper()
        self.client=None;self.application=None
        self.hardware_crypto=None;self.virtual_crypto=None
        self.hardware_state=HardwareConnection();self.virtual_state=VirtualConnection()
        self.hardware_task=None;self.virtual_task=None
        self.queue=asyncio.Queue(maxsize=128);self.hardware_fault=asyncio.Event()
        self.virtual_fault=asyncio.Event();self.refresh_requested=asyncio.Event();self.hardware_generation=0
        self.serial_lock=asyncio.Lock()
        self.virtual_connected=False;self.host_device=None
        self.last_device=None;self.rssi=None;self.device_seen=asyncio.Event()
        self.hardware_error=None;self.virtual_error=None
        self.last_buttons=None;self.last_button_time=None
        self.last_mapped_buttons=None
        self.latest_button_frame=None;self.input_shift_pressed=False;self.repeater=ShiftRepeat()
        self.sent_shift_pressed=False
        self.held_shift=HeldShift(name)
        self.button_mapper=ButtonMapper(name,shift_field=worker.config['shift_field'],
            threshold=worker.config['threshold'],release_threshold=worker.config.get('release_threshold'),
            fast_release=worker.fast_release)
        self.battery=None
        self.stats={'physical_packets':0,'host_packets':0,'button_packets':0,'auth_errors':0,
                    'commands_without_hardware':0,'hardware_reconnects':0}
        self.events=deque(maxlen=24)

    @property
    def active(self):
        return bool(self.virtual_connected and self.virtual_crypto and self.virtual_crypto.ready and
                    self.application and self.application.chars[ASYNC].notifying)

    @property
    def hardware_active(self):
        return bool(self.worker.hardware_enabled and self.client and self.client.is_connected and
                    self.hardware_crypto and self.hardware_crypto.ready)

    def event(self,message):
        self.events.append(dict(time=time.strftime('%H:%M:%S'),message=message))
        print(f'Play {self.name}: {message}',file=sys.stderr,flush=True)

    def set_virtual(self,event):
        previous=self.virtual_state.state.value
        if self.virtual_state.transition(event):self.event('Virtual: '+previous+' → '+self.virtual_state.state.value)

    def set_hardware(self,event):
        previous=self.hardware_state.state.value
        if self.hardware_state.transition(event):self.event('Physical: '+previous+' → '+self.hardware_state.state.value)

    def status(self):
        return dict(side=self.name,state=self.virtual_state.state.value,
                    virtual_transport=self.worker.config.get('virtual_transport','ble'),
                    dircon=self.application.status() if self.application and hasattr(self.application,'status') else None,
                    virtual_state=self.virtual_state.state.value,
                    virtual_state_age_s=round(time.monotonic()-self.virtual_state.since,1),
                    hardware_state=self.hardware_state.state.value,
                    hardware_state_age_s=round(time.monotonic()-self.hardware_state.since,1),
                    address=self.address,adapter=self.adapter.get('adapter'),adapter_address=self.adapter['address'],
                    error=self.virtual_error or self.hardware_error,hardware_error=self.hardware_error,virtual_error=self.virtual_error,
                    physical_connected=bool(self.client and self.client.is_connected),
                    physical_handshake=bool(self.hardware_crypto and self.hardware_crypto.ready),
                    advertising=bool(self.application and self.application.advertising),
                    virtual_connected=self.virtual_connected,handshake=bool(self.virtual_crypto and self.virtual_crypto.ready),
                    subscribed=bool(self.application and self.application.chars[ASYNC].notifying),
                    buttons_available=self.active and self.hardware_active,
                    last_buttons=self.last_buttons,button_age_s=None if self.last_button_time is None else round(time.monotonic()-self.last_button_time,1),
                    mapped_buttons=self.last_mapped_buttons,shift_field=self.button_mapper.shift_field,
                    press_threshold=self.button_mapper.threshold,release_threshold=self.button_mapper.effective_release_threshold,
                    configured_release_threshold=self.button_mapper.release_threshold,
                    battery=self.battery,rssi=self.rssi,counters=dict(self.stats),events=list(self.events))

    def seen(self,device,advertisement):
        payload=advertisement.manufacturer_data.get(ZWIFT_COMPANY,b'')
        if not payload or payload[0]!=(3 if self.name=='left' else 2):return
        self.last_device=device;self.rssi=advertisement.rssi;self.device_seen.set()

    def notify(self,uuid,data,generation=None):
        if generation is not None and generation!=self.hardware_generation:return
        try:self.queue.put_nowait((uuid,bytes(data),time.monotonic()))
        except asyncio.QueueFull:
            self.hardware_error='Physical notification queue overflow'
            self.hardware_fault.set()

    def publish_plain(self,uuid,plaintext):
        if self.application and self.virtual_crypto and self.virtual_crypto.ready:
            try:
                char=self.application.chars[uuid]
                char.publish(self.virtual_crypto.encrypt(plaintext))
                if uuid==ASYNC and plaintext[:1]==b'\x07' and char.notifying and self.active:
                    values={k:v for k,w,v,raw in slices(plaintext[1:]) if w==0}
                    pressed=values.get(self.button_mapper.shift_field)==0
                    queued=self.worker.commit_queue.active if self.worker.commit_mode else None
                    token=queued['token'] if queued and queued['side']==self.name else None
                    generated=queued['generated'] if token else (self.repeater.count>1 and not self.repeater.native)
                    if pressed!=self.sent_shift_pressed:
                        self.worker.trace('output',side=self.name,time=time.monotonic(),pressed=pressed,
                                          generated=generated,token=token,physical_held=self.input_shift_pressed)
                    if pressed and not self.sent_shift_pressed:
                        chord=not token and any(s is not self and s.input_shift_pressed and s.active for s in self.worker.sides.values())
                        self.worker.shift_event('cancel' if chord else 'press',self.name,
                                                reason='Both paddles held' if chord else '',
                                                generated=generated,token=token)
                    self.sent_shift_pressed=pressed
            except Exception as exc:
                self.virtual_error=f'Virtual publish: {type(exc).__name__}: {exc}'
                self.virtual_fault.set()

    def neutralize(self,clear=True):
        self.button_mapper.reset()
        self.reset_repeat()
        if clear:self.last_buttons=None;self.last_mapped_buttons=None;self.last_button_time=None
        self.publish_plain(ASYNC,neutral_buttons(self.name))

    def reset_repeat(self):
        self.worker.shift_event('cancel',self.name,reason='Controller input reset')
        self.sent_shift_pressed=False
        self.latest_button_frame=None;self.input_shift_pressed=False;self.repeater.reset()
        self.worker.reset_commits()

    def repeat_frame(self):
        message=self.latest_button_frame
        if (message is None or not self.worker.swap or
                not self.active or not self.hardware_active):return message
        key=self.button_mapper.shift_field
        active=self.worker.commit_queue.active
        pressed=bool(active and active['side']==self.name) if self.worker.commit_mode else self.repeater.output
        return b'\x07'+b''.join(uint_field(k,int(not pressed)) if k==key and w==0 else raw
                                for k,w,v,raw in slices(message[1:]))

    def map_buttons(self,plaintext):
        mapped=self.button_mapper.map(plaintext) if self.worker.swap else plaintext
        if plaintext[:1]==b'\x07':
            try:
                self.last_buttons={str(k):v for k,w,v,raw in slices(plaintext[1:]) if w==0}
                self.last_mapped_buttons={str(k):v for k,w,v,raw in slices(mapped[1:]) if w==0}
            except Exception as exc:
                self.last_buttons={'decode_error':str(exc)};self.last_mapped_buttons=None
            self.last_button_time=time.monotonic();self.stats['button_packets']+=1
            self.latest_button_frame=mapped
            self.input_shift_pressed=bool(self.last_mapped_buttons and
                self.last_mapped_buttons.get(str(self.button_mapper.shift_field))==0)
            self.worker.trace('mapped',side=self.name,time=time.monotonic(),pressed=self.input_shift_pressed,
                              magnitude=abs((self.last_buttons.get('8',0)>>1)^-(self.last_buttons.get('8',0)&1)),
                              small_button=self.last_buttons.get(str(self.button_mapper.shift_field)),
                              fast_release=self.worker.fast_release,press_threshold=self.button_mapper.threshold,
                              release_threshold=self.button_mapper.effective_release_threshold)
            self.worker.update_repeats(current=self)
            mapped=self.repeat_frame()
        return mapped

    async def receive_hardware(self):
        while True:
            uuid,data,received_at=await self.queue.get();self.stats['physical_packets']+=1
            if uuid in (ASYNC,TX):
                if data.startswith(RIDEON) and len(data)==72:
                    self.hardware_crypto.accept_device(data)
                    self.set_hardware('active');self.hardware_error=None
                    self.event('Independent physical handshake established')
                    continue  # Physical public keys never reach the virtual session.
                if not self.hardware_crypto.ready:continue
                try:plain=self.hardware_crypto.decrypt(data)
                except Exception:
                    self.stats['auth_errors']+=1;raise
                if plain[:1]==b'\x07':
                    self.worker.trace('input',side=self.name,time=received_at,decoded_at=time.monotonic(),
                                      fields={str(k):v for k,w,v,raw in slices(plain[1:]) if w==0})
                plain=self.map_buttons(plain)
                self.publish_plain(uuid,plain)
            else:
                if uuid==BATTERY and len(data)==1 and data[0]<=100:self.battery=data[0]
                if self.application and uuid in self.application.chars:self.application.chars[uuid].publish(data)

    async def write_hardware(self,uuid,value,encrypted=False,deadline=None):
        if not self.hardware_active:
            self.stats['commands_without_hardware']+=1
            return False  # No stale commands or haptics are queued for later replay.
        try:
            async with self.serial_lock:
                if deadline is not None and time.monotonic()>deadline:return False
                if not self.hardware_active:
                    self.stats['commands_without_hardware']+=1;return False
                if encrypted:value=self.hardware_crypto.encrypt(value)
                await asyncio.wait_for(self.client.write_gatt_char(uuid,value,response=False),8)
            return True
        except Exception as exc:
            self.hardware_error=f'Physical write: {type(exc).__name__}: {exc}'
            self.event(self.hardware_error);self.hardware_fault.set()
            # A physical failure must not turn into a virtual GATT write failure.
            return False

    async def write(self,uuid,value):
        self.stats['host_packets']+=1
        if uuid==RX:
            if value.startswith(RIDEON) and len(value)==72:
                endpoint=Endpoint();reply=endpoint.accept_host(value)
                self.virtual_crypto=endpoint
                self.application.chars[TX].publish(reply)
                self.event('Independent virtual handshake established')
                self.neutralize(clear=False)
                if self.active:self.set_virtual('active')
                return
            if not self.virtual_crypto or not self.virtual_crypto.ready:
                # Short RideOn probes precede the full key exchange. They do
                # not start, stop or re-key the independently connected hardware.
                if value.startswith(RIDEON) and len(value)<=8:return
                raise ProtocolError('Virtual Play handshake not established')
            try:plaintext=self.virtual_crypto.decrypt(value)
            except Exception:
                self.stats['auth_errors']+=1;raise
            # Capture application commands, never key-exchange/session material.
            # Only the captured short shift waveform is eligible for suppression;
            # connection, limit and unknown feedback remain unchanged.
            self.worker.trace('host-command',side=self.name,time=time.monotonic(),
                              uuid=uuid,payload_hex=plaintext.hex())
            if (self.worker.local_shift_haptics and
                    self.worker.haptics.suppress(self.name,plaintext,time.monotonic())):
                self.worker.trace('haptic-suppressed',side=self.name,time=time.monotonic())
                return
            await self.write_hardware(RX,plaintext,encrypted=True)
        else:
            await self.write_hardware(uuid,value)

    async def read(self,uuid):
        # Virtual reads always work from the virtual profile/cache, including
        # while physical links are disabled, asleep or reconnecting.
        return self.application.chars[uuid].value

    async def hardware_loop(self):
        from bleak import BleakClient
        try:
            while self.worker.hardware_enabled and not self.worker.stop.is_set():
                waiters=[];attempted_device=None
                try:
                    if self.last_device is None:
                        self.set_hardware('wait')
                        await self.device_seen.wait()
                    self.set_hardware('connect');self.hardware_error=None
                    central=await self.worker.resolve_central()
                    self.hardware_generation+=1
                    self.hardware_fault.clear();self.queue=asyncio.Queue(maxsize=128)
                    lost=asyncio.Event()
                    attempted_device=self.last_device
                    self.client=BleakClient(attempted_device,bluez={'adapter':central['adapter']},
                        timeout=25,disconnected_callback=lambda _:lost.set())
                    async with self.worker.connect_lock:
                        await asyncio.wait_for(self.client.connect(),30)
                    self.set_hardware('discover')
                    firmware=bytes(await self.client.read_gatt_char(str(UUID(bytes=bluetooth_uuid(0x2a26))))).decode().rstrip('\x00')
                    if firmware!='1.3.1':raise ValueError(f'Unsupported physical Play firmware {firmware}')
                    available={c.uuid:c for s in self.client.services for c in s.characteristics}
                    if not {ASYNC,RX,TX,EXTRA}.issubset(available):raise ValueError('Incomplete physical Play profile')
                    for uuid,char in available.items():
                        if 'notify' in char.properties or 'indicate' in char.properties:
                            if uuid in (ASYNC,TX,EXTRA,BATTERY):
                                await self.client.start_notify(uuid,lambda c,d,u=uuid,g=self.hardware_generation:self.notify(u,d,g))
                    if BATTERY in available:
                        data=bytes(await self.client.read_gatt_char(BATTERY))
                        if len(data)==1 and data[0]<=100:
                            self.battery=data[0]
                            if self.application:self.application.chars[BATTERY].publish(data)
                    self.hardware_crypto=Endpoint();self.set_hardware('handshake')
                    receiver=asyncio.create_task(self.receive_hardware())
                    waiters=[receiver,asyncio.create_task(lost.wait()),asyncio.create_task(self.hardware_fault.wait())]
                    await self.client.write_gatt_char(RX,self.hardware_crypto.hello(),response=False)
                    done,_=await asyncio.wait(waiters,return_when=asyncio.FIRST_COMPLETED)
                    if receiver in done:receiver.result()
                    self.event('Physical link lost; reconnecting immediately')
                except asyncio.CancelledError:raise
                except Exception as exc:
                    self.hardware_error=f'{type(exc).__name__}: {exc}';self.event('Physical connection: '+self.hardware_error)
                    if ('not found' in str(exc).lower() or 'UnknownObject' in str(exc)) and self.last_device is attempted_device:
                        # BlueZ removed this device object. A fresh child advertisement
                        # provides a valid path; don't hammer a stale cached object.
                        self.last_device=None;self.device_seen.clear()
                    await asyncio.sleep(.2)
                finally:
                    for task in waiters:task.cancel()
                    await asyncio.gather(*waiters,return_exceptions=True)
                    self.hardware_generation+=1
                    had_session=bool(self.hardware_crypto and self.hardware_crypto.ready)
                    self.hardware_crypto=None
                    if had_session:self.neutralize()  # Release buttons; retain the virtual connection and key.
                    if self.client:
                        try:await asyncio.wait_for(self.client.disconnect(),5)
                        except Exception:pass
                    self.client=None
                if self.worker.hardware_enabled:
                    self.stats['hardware_reconnects']+=1;self.set_hardware('drop')
                    await asyncio.sleep(0)  # Yield, then retry; no idle/sleep lease.
        finally:
            self.hardware_crypto=None;self.client=None;self.set_hardware('disable')

    async def virtual_loop(self):
        try:
            while not self.worker.stop.is_set():
                try:
                    self.virtual_fault.clear()
                    if self.worker.config.get('virtual_transport','ble')=='dircon':
                        from .play_dircon import DirconApplication
                        self.application=await DirconApplication.create(self)
                    else:
                        self.adapter=await self.worker.resolve_virtual(self.name)
                        self.application=await GattApplication.create(self)
                    await self.application.advertise()
                    self.set_virtual('advertise');self.virtual_error=None
                    while not self.worker.stop.is_set() and not self.virtual_fault.is_set():
                        if self.refresh_requested.is_set() and not self.virtual_connected:
                            self.refresh_requested.clear()
                            await self.application.refresh_advertisement()
                            self.set_virtual('advertise')
                            self.event('Virtual advertisement refreshed; physical link unchanged')
                        if self.virtual_connected:
                            self.set_virtual('active' if self.active else 'pending')
                            # Independent encrypted heartbeat keeps the virtual
                            # controller usable even with no physical controller.
                            if self.virtual_crypto and self.virtual_crypto.ready:self.publish_plain(ASYNC,b'\x15')
                        await asyncio.sleep(1)
                except asyncio.CancelledError:raise
                except Exception as exc:
                    self.virtual_error=f'{type(exc).__name__}: {exc}';self.event('Virtual link: '+self.virtual_error)
                finally:
                    self.reset_repeat()
                    if self.application:await self.application.close()
                    self.application=None;self.virtual_crypto=None;self.virtual_connected=False;self.host_device=None
                    self.set_virtual('offline')
                if not self.worker.stop.is_set():await asyncio.sleep(1)
        finally:self.set_virtual('offline')

    def connected(self,device,connected):
        # A true event here must come from a write to our GATT application,
        # not a generic BlueZ link event (which also includes our BLE clients).
        if connected:
            if self.host_device not in (None,device):
                self.virtual_error='Additional host connection rejected'
                asyncio.create_task(self.worker.disconnect(device));return
            if not self.virtual_connected:
                self.virtual_error=None
                self.set_virtual('connect');self.event(f'Zwift GATT host claimed: {device}')
            self.host_device=device;self.virtual_connected=True
        elif self.host_device==device:
            self.reset_repeat()
            self.host_device=None;self.virtual_connected=False;self.virtual_crypto=None
            self.set_virtual('disconnect');self.event('Zwift connection closed; physical link unchanged')
            self.refresh_requested.set()
            if self.application:
                for uuid,char in self.application.chars.items():
                    char.notifying=False
                    if uuid in (ASYNC,TX):char.value=b''

    async def recover_virtual(self,reason):
        if self.active:return
        self.set_virtual('retry');self.event(reason)
        if self.host_device:
            device=self.host_device;await self.worker.disconnect(device)
            if self.host_device==device:self.connected(device,False)
        self.refresh_requested.set()
        self.virtual_error=None


# BlueZ types are imported only inside the optional worker.
def bluez_types():
    from dbus_fast.service import ServiceInterface,method,dbus_property
    from dbus_fast.constants import PropertyAccess
    from dbus_fast import Variant, DBusError
    class Objects(ServiceInterface):
        def __init__(self,objects):super().__init__('org.freedesktop.DBus.ObjectManager');self.objects=objects
        @method()
        def GetManagedObjects(self)->'a{oa{sa{sv}}}':return self.objects
    class Service(ServiceInterface):
        def __init__(self,uuid):super().__init__('org.bluez.GattService1');self.uuid=uuid
        @dbus_property(access=PropertyAccess.READ)
        def UUID(self)->'s':return self.uuid
        @dbus_property(access=PropertyAccess.READ)
        def Primary(self)->'b':return True
    class Characteristic(ServiceInterface):
        def __init__(self,side,uuid,service,flags,value):
            super().__init__('org.bluez.GattCharacteristic1')
            self.side,self.uuid,self.service,self.flags,self.value=side,uuid,service,flags,value
            self.notifying=False
        @dbus_property(access=PropertyAccess.READ)
        def UUID(self)->'s':return self.uuid
        @dbus_property(access=PropertyAccess.READ)
        def Service(self)->'o':return self.service
        @dbus_property(access=PropertyAccess.READ)
        def Flags(self)->'as':return self.flags
        @dbus_property(access=PropertyAccess.READ)
        def Value(self)->'ay':return self.value
        @dbus_property(access=PropertyAccess.READ)
        def Notifying(self)->'b':return self.notifying
        def publish(self,value):
            self.value=bytes(value)
            if self.notifying:self.emit_properties_changed({'Value':self.value})
        @method()
        async def ReadValue(self,options:'a{sv}')->'ay':
            if 'read' not in self.flags:raise DBusError('org.bluez.Error.NotPermitted','Not readable')
            try:
                self.value=await asyncio.wait_for(self.side.read(self.uuid),8)
                offset=options.get('offset',Variant('q',0)).value
                return self.value[offset:]
            except Exception as e:raise DBusError('org.bluez.Error.Failed',str(e))
        @method()
        async def WriteValue(self,value:'ay',options:'a{sv}'):
            if not set(self.flags)&{'write','write-without-response'}:
                raise DBusError('org.bluez.Error.NotPermitted','Not writable')
            if options.get('offset',Variant('q',0)).value:
                raise DBusError('org.bluez.Error.InvalidOffset','Offset writes unsupported')
            try:
                if 'device' in options:
                    device=options['device'].value
                    self.side.connected(device,True)
                    if self.side.host_device!=device:
                        raise ValueError(f'A different host already owns this controller: owner={self.side.host_device}, writer={device}')
                await asyncio.wait_for(self.side.write(self.uuid,bytes(value)),8)
            except Exception as e:
                self.side.virtual_error=f'Host write: {type(e).__name__}: {e}'
                raise DBusError('org.bluez.Error.Failed',str(e))
        @method()
        def StartNotify(self):
            self.notifying=True;self.emit_properties_changed({'Notifying':True})
            if self.uuid==ASYNC and self.side.virtual_crypto and self.side.virtual_crypto.ready:
                self.side.neutralize(clear=False)
                if self.side.active:self.side.set_virtual('active')
        @method()
        def StopNotify(self):
            self.notifying=False;self.emit_properties_changed({'Notifying':False})
            if self.uuid==ASYNC:self.side.reset_repeat()
    class Advertisement(ServiceInterface):
        def __init__(self,side):super().__init__('org.bluez.LEAdvertisement1');self.side=side
        @dbus_property(access=PropertyAccess.READ)
        def Type(self)->'s':return 'peripheral'
        @dbus_property(access=PropertyAccess.READ)
        def ServiceUUIDs(self)->'as':return [SERVICE]
        @dbus_property(access=PropertyAccess.READ)
        def LocalName(self)->'s':return 'vPlay '+self.side.name.title()
        @dbus_property(access=PropertyAccess.READ)
        def Discoverable(self)->'b':return True
        @dbus_property(access=PropertyAccess.READ)
        def ManufacturerData(self)->'a{qv}':
            address=bytes.fromhex(self.side.adapter['address'].replace(':',''))
            return {ZWIFT_COMPANY:Variant('ay',bytes([3 if self.side.name=='left' else 2])+address[-2:])}
        @method()
        def Release(self):pass
    return Objects,Service,Characteristic,Advertisement


def virtual_profile(side):
    """The observed 1.3.1 characteristic layout with an explicit virtual identity."""
    short=lambda value:str(UUID(bytes=bluetooth_uuid(value)))
    serial=('03-' if side.name=='left' else '02-')+side.adapter['address'].replace(':','')
    return [(short(0x180a),[(short(0x2a29),['read'],b'ftms56'),
                           (short(0x2a26),['read'],b'1.3.1'),
                           (short(0x2a27),['read'],b'virtual'),
                           (short(0x2a25),['read'],serial.encode())]),
            (short(0x180f),[(BATTERY,['read','notify'],bytes([side.battery if side.battery is not None else 0]))]),
            (SERVICE,[(ASYNC,['notify'],b''),(RX,['write-without-response'],b''),
                      (TX,['read','indicate'],b''),(EXTRA,['read','write','write-without-response','indicate'],b'')])]


class GattApplication:
    def __init__(self,side):
        self.side=side;self.bus=side.worker.bus;self.root='/ftms56_play/'+side.name
        self.exports=[];self.chars={};self.advertising=False;self.registered=False
        self.manager=self.admanager=None
        self.ad_lock=asyncio.Lock()

    @classmethod
    async def create(cls,side):
        from dbus_fast import Variant
        Objects,Service,Characteristic,Advertisement=bluez_types()
        app=cls(side);objects={}
        try:
            for i,(uuid,characteristics) in enumerate(virtual_profile(side)):
                path=app.root+f'/service{i}'
                app.bus.export(path,Service(uuid));app.exports.append(path)
                objects[path]={'org.bluez.GattService1':{'UUID':Variant('s',uuid),'Primary':Variant('b',True)}}
                for j,(char_uuid,flags,value) in enumerate(characteristics):
                    cp=path+f'/char{j}'
                    instance=Characteristic(side,char_uuid,path,flags,value)
                    app.chars[char_uuid]=instance
                    app.bus.export(cp,instance);app.exports.append(cp)
                    objects[cp]={'org.bluez.GattCharacteristic1':{'UUID':Variant('s',char_uuid),'Service':Variant('o',path),
                                'Flags':Variant('as',flags),'Value':Variant('ay',value)}}
            app.bus.export(app.root,Objects(objects));app.exports.append(app.root)
            app.bus.export(app.root+'/advertisement',Advertisement(side));app.exports.append(app.root+'/advertisement')
            path='/org/bluez/'+side.adapter['adapter']
            node=await app.bus.introspect('org.bluez',path)
            proxy=app.bus.get_proxy_object('org.bluez',path,node)
            app.manager=proxy.get_interface('org.bluez.GattManager1')
            app.admanager=proxy.get_interface('org.bluez.LEAdvertisingManager1')
            await asyncio.wait_for(app.manager.call_register_application(app.root,{}),8)
            app.registered=True
            return app
        except BaseException:
            await app.close();raise

    async def advertise(self):
        async with self.ad_lock:
            await asyncio.wait_for(self.admanager.call_register_advertisement(self.root+'/advertisement',{}),8)
            self.advertising=True

    async def refresh_advertisement(self):
        async with self.ad_lock:
            if self.side.virtual_connected or not self.registered:return
            if self.advertising:
                await asyncio.wait_for(self.admanager.call_unregister_advertisement(self.root+'/advertisement'),3)
                self.advertising=False
            await asyncio.wait_for(self.admanager.call_register_advertisement(self.root+'/advertisement',{}),8)
            self.advertising=True

    async def close(self):
        # Disconnect this virtual side so Zwift observes link loss rather than
        # retaining a pressed state; leave the other side running independently.
        if self.side.host_device:
            await self.side.worker.disconnect(self.side.host_device)
        async with self.ad_lock:
            if self.advertising:
                try:await asyncio.wait_for(self.admanager.call_unregister_advertisement(self.root+'/advertisement'),3)
                except Exception:pass
            if self.registered:
                try:await asyncio.wait_for(self.manager.call_unregister_application(self.root),3)
                except Exception:pass
            for path in reversed(self.exports):self.bus.unexport(path)
            self.advertising=False;self.registered=False



class Worker:
    def __init__(self,config):
        self.config=config;self.swap=config['swap'];self.hardware_enabled=config.get('hardware_enabled',False)
        self.repeat_rate=config.get('repeat_rate',0)
        self.single_press_ms=config.get('single_press_ms',0)
        self.commit_queue=ShiftQueue();self.commit_mode=False
        self.repeat_delay_ms=config.get('repeat_delay_ms',100)
        self.fast_release=config.get('fast_release',False)
        self.max_auto_shifts=config.get('max_auto_shifts',5)
        self.local_shift_haptics=config.get('local_shift_haptics',False)
        self.haptics=ShiftHaptics()
        self.tracing=False
        self.shift_event_id=0
        self.sides={};self.stop=asyncio.Event();self.bus=None
        self.connect_lock=asyncio.Lock();self.scanner_error=None;self.scanner=ScannerProcess()

    def trace(self,kind,**values):
        if self.tracing:print(json.dumps({'trace_event':dict(kind=kind,**values)}),flush=True)

    def shift_event(self,kind,side,reason='',**extra):
        self.shift_event_id+=1
        event=dict(id=self.shift_event_id,kind=kind,side=side,
              direction=1 if side=='right' else -1,time=time.monotonic(),reason=reason,**extra)
        if kind=='cancel':self.haptics.clear()
        elif kind=='press' and self.local_shift_haptics:
            self.haptics.sent(side,shift_key(event),event['time'])
        print(json.dumps({'shift_event':event}),flush=True)
        return event

    def update_repeats(self,current=None,now=None):
        now=time.monotonic() if now is None else now
        chord=sum(s.input_shift_pressed and s.active and s.hardware_active for s in self.sides.values())>1
        if self.single_press_ms and self.repeat_rate and self.swap and not chord:
            self.commit_mode=True
            previous=self.commit_queue.active
            for side in self.sides.values():
                eligible=side.active and side.hardware_active
                actions=side.held_shift.step(bool(eligible and side.input_shift_pressed),now,
                                            self.repeat_rate,self.repeat_delay_ms,self.max_auto_shifts,self.single_press_ms)
                for action,token in actions:
                    if action=='send':self.commit_queue.append(side.name,token)
                    elif action=='preview':self.shift_event('preview',side.name,token=token)
                    else:self.shift_event('discard',side.name,tokens=token)
            self.commit_queue.tick(now)
            active=self.commit_queue.active
            for side in self.sides.values():
                before=bool(previous and previous['side']==side.name)
                after=bool(active and active['side']==side.name)
                if before!=after and side is not current and side.active and side.hardware_active:
                    side.publish_plain(ASYNC,side.repeat_frame() or neutral_buttons(side.name))
            return
        if self.commit_mode:self.reset_commits()
        # Preserve Zwift's two-paddle SRAM chord instead of producing two
        # competing streams of taps. Resume only the remaining held side.
        chord=sum(s.input_shift_pressed and s.active and s.hardware_active for s in self.sides.values())>1
        for side in self.sides.values():
            eligible=side.active and side.hardware_active
            previous=side.repeater.output
            output=side.repeater.step(bool(eligible and side.input_shift_pressed),
                                     self.repeat_rate,now,self.repeat_delay_ms,self.max_auto_shifts,
                                     native=not self.swap or chord)
            if side is not current and eligible and output!=previous:
                frame=side.repeat_frame()
                if frame is not None:side.publish_plain(ASYNC,frame)

    def reset_commits(self):
        active=self.commit_queue.active
        self.commit_queue.reset()
        for side in self.sides.values():side.held_shift.cancel(side.input_shift_pressed)
        if active:
            side=self.sides.get(active['side'])
            if side and side.active:side.publish_plain(ASYNC,neutral_buttons(side.name))
        if self.commit_mode:
            self.shift_event('cancel',active['side'] if active else 'left',reason='Committed shift stream reset')
        self.commit_mode=False

    def shift_controls_busy(self):
        return self.commit_queue.busy or any(s.input_shift_pressed for s in self.sides.values())

    async def repeat_loop(self):
        while not self.stop.is_set():
            self.update_repeats()
            await asyncio.sleep(.01)

    async def resolve_virtual(self,name):
        inventory=await discover_adapters();address=self.config[name]['adapter'].upper()
        rows=[a for a in inventory['adapters'] if a['address']==address]
        if len(rows)!=1:raise ValueError(f'{name} virtual adapter missing: {address}')
        row=rows[0]
        if not row['powered'] or not row['gatt_server'] or row['available_advertisements']<1:
            raise ValueError(f'{name} virtual adapter not ready')
        return row

    async def resolve_central(self):
        inventory=await discover_adapters();token=self.config['central_adapter']
        rows=[a for a in inventory['adapters'] if token.upper()==a['address'] or token==a['adapter']]
        if len(rows)!=1 or not rows[0]['powered']:raise ValueError('Physical BLE adapter missing or powered off')
        if self.config.get('virtual_transport','ble')=='ble' and rows[0]['address'] in {self.config[s]['adapter'].upper() for s in ('left','right')}:
            raise ValueError('Physical connections require a separate central adapter')
        return rows[0]

    async def set_hardware_enabled(self,enabled):
        self.hardware_enabled=enabled
        if enabled:
            for side in self.sides.values():
                if side.hardware_task is None or side.hardware_task.done():
                    side.hardware_task=asyncio.create_task(side.hardware_loop())
        else:
            tasks=[side.hardware_task for side in self.sides.values() if side.hardware_task]
            for task in tasks:task.cancel()
            await asyncio.gather(*tasks,return_exceptions=True)
            for side in self.sides.values():
                side.hardware_task=None;side.set_hardware('disable')

    async def control(self,command):
        if (set(command)=={'action','enabled'} and command['action']=='local-shift-haptics'
                and type(command['enabled']) is bool):
            self.local_shift_haptics=command['enabled'];self.haptics.clear();return
        if (set(command)=={'action','side','key','time'} and command['action']=='shift-haptic'
                and command['side'] in self.sides and isinstance(command['key'],str)):
            side=self.sides[command['side']];key=command['key']
            sent=command['time']
            if type(sent) not in (int,float) or not -.01<=time.monotonic()-sent<=.25:return
            if (self.local_shift_haptics and side.active and side.hardware_active
                    and self.haptics.local(side.name,key,time.monotonic())):
                ok=await side.write_hardware(RX,LOCAL_SHIFT_BUZZ,encrypted=True,deadline=sent+.25)
                if not ok:self.haptics.failed(side.name,key)
                self.trace('haptic-local',side=side.name,key=key,time=time.monotonic(),written=bool(ok))
            return
        if set(command)=={'action','window_ms'} and command['action']=='single-press-window':
            if not valid_single_window(command['window_ms']):
                raise ValueError('Single-press window must be 0, 500, 600, 700, 750, 800, 900 or 1000 ms')
            if self.shift_controls_busy():raise ValueError('Release both paddles and let queued shifts finish')
            self.reset_commits();self.single_press_ms=command['window_ms']
            return
        if command=={'action':'stop'}:self.stop.set()
        elif set(command)=={'action','rate'} and command['action']=='repeat':
            if not valid_rate(command['rate']):raise ValueError('Shift repeat rate must be 0 (None) or an integer from 5 to 9')
            if self.shift_controls_busy():
                raise ValueError('Release both shift paddles before changing repeat rate')
            self.repeat_rate=command['rate']
            for side in self.sides.values():side.repeater.reset()
        elif set(command)=={'action','delay_ms'} and command['action']=='repeat-delay':
            if not valid_delay(command['delay_ms']):raise ValueError('Repeat delay must be 50, 75, 100, 125, 250, 375, 425, 500 or 750 ms')
            if self.shift_controls_busy():
                raise ValueError('Release both shift paddles before changing repeat delay')
            self.repeat_delay_ms=command['delay_ms']
            for side in self.sides.values():side.repeater.reset()
        elif set(command)=={'action','enabled'} and command['action']=='trace' and type(command['enabled']) is bool:
            self.tracing=command['enabled']
        elif set(command)=={'action','count'} and command['action']=='max-auto-shifts':
            if not valid_max_shifts(command['count']):raise ValueError('Max auto-shifts must be 2, 3, 4 or 5')
            if self.shift_controls_busy():raise ValueError('Release both shift paddles before changing max auto-shifts')
            self.max_auto_shifts=command['count']
        elif set(command)=={'action','press','release'} and command['action']=='thresholds':
            if not valid_thresholds(command['press'],command['release']):
                raise ValueError('Press must be an integer 1–100; release must be an integer 0 to press minus 1')
            if self.shift_controls_busy():
                raise ValueError('Release both shift paddles before changing thresholds')
            self.config['threshold']=command['press'];self.config['release_threshold']=command['release']
            for side in self.sides.values():
                side.button_mapper.threshold=command['press']
                side.button_mapper.release_threshold=command['release']
        elif set(command)=={'action','enabled'} and command['action']=='fast-release' and type(command['enabled']) is bool:
            if self.shift_controls_busy():
                raise ValueError('Release both shift paddles before changing fast release')
            self.fast_release=command['enabled']
            for side in self.sides.values():side.button_mapper.fast_release=self.fast_release
        elif set(command)=={'action','enabled'} and command['action']=='hardware' and type(command['enabled']) is bool:
            await self.set_hardware_enabled(command['enabled'])
        elif command.get('action') in ('rearm','retry-left','retry-right') and set(command)=={'action'}:
            targets=list(self.sides.values()) if command['action']=='rearm' else [self.sides[command['action'][6:]]]
            for side in targets:await side.recover_virtual('Virtual pairing retry requested')
        elif set(command)=={'action','enabled'} and command['action']=='swap' and type(command['enabled']) is bool:
            if any(s.virtual_connected for s in self.sides.values()):raise ValueError('Disconnect Zwift before changing button mapping')
            self.swap=command['enabled']
            for side in self.sides.values():side.neutralize()
        else:raise ValueError('Unknown controller command')

    async def disconnect(self,path):
        if path.startswith('dircon:'):
            for side in self.sides.values():
                if side.application and hasattr(side.application,'disconnect_host'):
                    await side.application.disconnect_host(path)
            return
        try:
            node=await asyncio.wait_for(self.bus.introspect('org.bluez',path),3)
            obj=self.bus.get_proxy_object('org.bluez',path,node)
            await asyncio.wait_for(obj.get_interface('org.bluez.Device1').call_disconnect(),3)
        except Exception:pass

    def connection_message(self,message):
        if message.interface!='org.freedesktop.DBus.Properties' or message.member!='PropertiesChanged':return
        if message.body[0]!='org.bluez.Device1' or 'Connected' not in message.body[1]:return
        # Connected=True does not identify the connection's role. A trainer or
        # power meter on this adapter must never become the virtual Play owner,
        # nor be disconnected as an alleged second Zwift host. WriteValue claims
        # ownership when a peer actually addresses our GATT application.
        if message.body[1]['Connected'].value:return
        for side in self.sides.values():
            if message.path==side.host_device:
                side.connected(message.path,False)

    async def commands(self):
        reader=asyncio.StreamReader(limit=4096)
        await asyncio.get_running_loop().connect_read_pipe(lambda:asyncio.StreamReaderProtocol(reader),sys.stdin.buffer)
        while True:
            line=await reader.readline()
            if not line:self.stop.set();return
            try:
                command=json.loads(line)
                await self.control(command)
                print('Play control applied: '+json.dumps(command,sort_keys=True)+
                      f' hardware_enabled={self.hardware_enabled}',file=sys.stderr,flush=True)
            except Exception as e:
                print(f'Play control rejected: {e}',file=sys.stderr,flush=True)
                print(json.dumps({'command_error':str(e)}),flush=True)

    async def scan(self):
        while not self.stop.is_set():
            try:
                central=await self.resolve_central()
                def seen(device,adv):
                    for side in self.sides.values():
                        if device.address.upper()==side.address:side.seen(device,adv)
                self.scanner_error=None
                await self.scanner.run(central['adapter'],{s.address for s in self.sides.values()},seen)
            except asyncio.CancelledError:raise
            except Exception as exc:
                self.scanner_error=f'{type(exc).__name__}: {exc}'
                await asyncio.sleep(1)  # Discovery failure cannot reset any established GATT session.

    async def run(self):
        from dbus_fast.aio import MessageBus
        from dbus_fast.constants import BusType
        from dbus_fast import Message
        self.bus=await MessageBus(bus_type=BusType.SYSTEM).connect()
        self.bus.add_message_handler(self.connection_message)
        await self.bus.call(Message(destination='org.freedesktop.DBus',path='/org/freedesktop/DBus',
            interface='org.freedesktop.DBus',member='AddMatch',signature='s',body=["type='signal',interface='org.freedesktop.DBus.Properties',member='PropertiesChanged',sender='org.bluez'"]))
        self.sides={name:Side(self,name,{'adapter':None,'address':self.config[name]['adapter'].upper()}) for name in ('left','right')}
        tasks=[asyncio.create_task(self.commands()),asyncio.create_task(self.scan()),asyncio.create_task(self.repeat_loop())]
        for side in self.sides.values():
            side.virtual_task=asyncio.create_task(side.virtual_loop());tasks.append(side.virtual_task)
        await self.set_hardware_enabled(self.hardware_enabled)
        try:
            while not self.stop.is_set():
                ready=[name for name,side in self.sides.items() if side.active]
                print(json.dumps({'enabled':True,'implemented':True,'ready':bool(ready),'ready_sides':ready,
                    'hardware_enabled':self.hardware_enabled,'state':'Play proxy running','swap_active':self.swap,
                    'repeat_rate':self.repeat_rate,'repeat_delay_ms':self.repeat_delay_ms,'single_press_ms':self.single_press_ms,'queued_shifts':len(self.commit_queue.pending),'fast_release':self.fast_release,'max_auto_shifts':self.max_auto_shifts,'local_shift_haptics':self.local_shift_haptics,
                    'scanner_error':self.scanner_error,'scanner':self.scanner.status(),'sides':{k:s.status() for k,s in self.sides.items()}}),flush=True)
                await asyncio.sleep(1)
        finally:
            await self.set_hardware_enabled(False)
            for task in tasks:task.cancel()
            await asyncio.gather(*tasks,return_exceptions=True)
            self.bus.disconnect()


async def main(path):
    worker=Worker(configuration(path))
    for sig in (signal.SIGINT,signal.SIGTERM):
        asyncio.get_running_loop().add_signal_handler(sig,worker.stop.set)
    await worker.run()


if __name__=='__main__':
    try:asyncio.run(main(sys.argv[1]))
    except Exception as exc:
        print(json.dumps({'fatal_error':f'{type(exc).__name__}: {exc}'}),flush=True)
        sys.exit(1)
