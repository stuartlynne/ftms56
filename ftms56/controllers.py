"""Bounded, read-only identification of Zwift Play controller generations.

This diagnostic neither initializes the button protocol nor advertises virtual
controllers. Keep firmware identification separate from the running trainer.
Protocol references and the proxy design are in docs/controller-proxy-plan.md.
"""

import asyncio
from datetime import datetime, timezone
from uuid import UUID

from .protocol import bluetooth_uuid

ZWIFT_COMPANY = 0x094A
PLAY_TYPES = {0x02: 'play-right', 0x03: 'play-left', 0x0E: 'play-linked'}
IDENTITY = {bluetooth_uuid(short): name for short, name in (
    (0x2A24, 'model'), (0x2A25, 'serial'), (0x2A26, 'firmware'),
    (0x2A27, 'hardware'), (0x2A29, 'manufacturer'), (0x2A19, 'battery_percent'))}


def identify(device, advertisement, adapter):
    payload = advertisement.manufacturer_data.get(ZWIFT_COMPANY, b'')
    if not payload or payload[0] not in PLAY_TYPES:
        return None  # A trainer's identical service UUID is not a Play controller.
    return dict(address=device.address, name=advertisement.local_name or device.name or 'Zwift Play',
                adapter=adapter, kind=PLAY_TYPES[payload[0]], device_type=payload[0],
                manufacturer_hex=bytes(payload).hex(), rssi=advertisement.rssi,
                advertised_services=list(advertisement.service_uuids),
                connected_to_this_host=bool(device.details.get('props', {}).get('Connected', False)))


async def inspect_device(device, adapter, timeout, client_factory):
    """Read standard identity/battery characteristics, then release the link."""
    result = dict(services=[], errors=[])
    client = client_factory(device, bluez={'adapter': adapter}, timeout=timeout)
    try:
        async with asyncio.timeout(timeout):
            await client.connect()
            for service in client.services:
                entry = dict(uuid=service.uuid, characteristics=[])
                result['services'].append(entry)
                for char in service.characteristics:
                    entry['characteristics'].append(dict(uuid=char.uuid, properties=list(char.properties)))
                    label = IDENTITY.get(UUID(char.uuid).bytes)
                    if label and 'read' in char.properties:
                        try:
                            data = bytes(await client.read_gatt_char(char))
                            if label == 'battery_percent':
                                if len(data) != 1 or data[0] > 100:
                                    raise ValueError('invalid battery percentage')
                                result[label] = data[0]
                            else:
                                result[label] = data.rstrip(b'\0').decode('utf-8', errors='replace')
                        except Exception as exc:
                            result['errors'].append(f'{label}: {type(exc).__name__}: {exc}')
    except Exception as exc:
        result['errors'].append(f'GATT inspection: {type(exc).__name__}: {exc}')
    finally:
        if client.is_connected:
            try:
                await asyncio.wait_for(client.disconnect(), 5)
            except Exception as exc:
                result['errors'].append(f'Disconnect: {type(exc).__name__}: {exc}')
    return result


async def discover(timeout=8, adapter='hci0', inspect=False, address=None):
    from bleak import BleakClient, BleakScanner
    result = dict(time=datetime.now(timezone.utc).isoformat(), adapter=adapter,
                  inspect=inspect, devices=[], errors=[])
    try:
        adapter = await resolve_adapter(adapter)
        # Manufacturer-only filtering after the scan also catches older firmware
        # which doesn't include the proprietary UUID in every advertisement.
        rows = await BleakScanner.discover(timeout=timeout, return_adv=True, bluez={'adapter': adapter})
        devices = {}
        for device, advertisement in rows.values():
            row = identify(device, advertisement, adapter)
            if row is None or address and row['address'].upper() != address.upper():
                continue
            devices[row['address']] = (device, row)
        inspect_allowed = inspect and (address is not None or len(devices) <= 2)
        if inspect and not inspect_allowed:
            result['errors'].append('More than two Play devices found; use --address to choose one for inspection')
        for device, row in devices.values():
            if inspect_allowed:
                if row['connected_to_this_host']:
                    row['inspection_skipped'] = 'Already connected; left existing connection untouched'
                else:
                    row.update(await inspect_device(device, adapter, timeout, BleakClient))
            result['devices'].append(row)
        if address and not result['devices']:
            result['errors'].append('Requested Play controller was not seen in this scan')
    except Exception as exc:
        result['errors'].append(f'Play discovery: {type(exc).__name__}: {exc}')
    return result


def adapter_inventory(objects, kernel_names=()):
    """Summarize BlueZ's usable radios without treating advertising sets as radios."""
    rows=[]
    def value(props,key,default=None):
        item=props.get(key,default)
        return getattr(item,'value',item)
    for path,interfaces in objects.items():
        if 'org.bluez.Adapter1' not in interfaces:
            continue
        props=interfaces['org.bluez.Adapter1']
        adv=interfaces.get('org.bluez.LEAdvertisingManager1',{})
        row=dict(adapter=path.rsplit('/',1)[-1],address=value(props,'Address','').upper(),
                 powered=value(props,'Powered',False),name=value(props,'Alias',''),
                 gatt_server='org.bluez.GattManager1' in interfaces,
                 advertising_instances=value(adv,'SupportedInstances',0)+value(adv,'ActiveInstances',0),
                 available_advertisements=value(adv,'SupportedInstances',0),
                 active_advertisements=value(adv,'ActiveInstances',0))
        rows.append(row)
    rows.sort(key=lambda row:row['adapter'])
    visible={r['adapter'] for r in rows}
    return dict(adapters=rows,kernel_only_adapters=sorted(set(kernel_names)-visible))


def peripheral_pair(inventory,left,right):
    """Resolve explicit identities and reject an ambiguous/unsupported pair."""
    selected=[]
    for token in (left,right):
        rows=[r for r in inventory['adapters'] if token.upper()==r['address'] or token==r['adapter']]
        if len(rows)!=1:
            raise ValueError(f'Adapter {token} is missing or ambiguous in BlueZ')
        row=rows[0]
        if not row['powered'] or not row['gatt_server'] or row['advertising_instances']<1:
            raise ValueError(f"Adapter {row['adapter']} is not powered with GATT/advertising support")
        if row.get('available_advertisements',row['advertising_instances']-row['active_advertisements'])<1:
            raise ValueError(f"Adapter {row['adapter']} has no free advertising instance")
        selected.append(row)
    if selected[0]['adapter']==selected[1]['adapter'] or selected[0]['address']==selected[1]['address']:
        raise ValueError('Virtual left and right require distinct adapters AND Bluetooth addresses')
    return dict(left=selected[0],right=selected[1],connection_test_required=True)


async def resolve_adapter(token):
    """Resolve a persistent radio address anew; retain existing hci-name support."""
    if ':' not in token:
        return token
    inventory = await discover_adapters()
    rows = [row for row in inventory['adapters'] if row['address'].upper() == token.upper()]
    if len(rows) != 1 or not rows[0]['powered']:
        raise ValueError(f'BLE adapter missing, ambiguous or powered off: {token}')
    return rows[0]['adapter']


async def discover_adapters():
    from pathlib import Path
    from dbus_fast.aio import MessageBus
    from dbus_fast.constants import BusType
    bus=await MessageBus(bus_type=BusType.SYSTEM).connect()
    try:
        async with asyncio.timeout(5):
            node=await bus.introspect('org.bluez','/')
            proxy=bus.get_proxy_object('org.bluez','/',node)
            objects=await proxy.get_interface('org.freedesktop.DBus.ObjectManager').call_get_managed_objects()
        names=[p.name for p in Path('/sys/class/bluetooth').glob('hci*') if p.name[3:].isdigit()]
        return adapter_inventory(objects,names)
    finally:
        bus.disconnect()
