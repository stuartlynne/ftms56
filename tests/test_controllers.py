"""Play identification must never initialize buttons or retain BLE ownership."""

import asyncio
import json
import sys
from types import SimpleNamespace

import pytest

from ftms56.controllers import identify, discover, inspect_device
from ftms56.protocol import bluetooth_uuid


def device(address='AA:BB:CC:DD:EE:FF', connected=False):
    return SimpleNamespace(address=address, name='Zwift Play', details={'props':{'Connected':connected}})


def advertisement(kind=3):
    return SimpleNamespace(manufacturer_data={0x094A:bytes([kind,0xee,0xff])},local_name='Zwift Play',rssi=-55,service_uuids=[])


@pytest.mark.parametrize('kind,label',[(2,'play-right'),(3,'play-left'),(14,'play-linked')])
def test_play_generations_are_identified_from_manufacturer_data(kind,label):
    row=identify(device(),advertisement(kind),'hci1')
    assert row['kind']==label and row['adapter']=='hci1' and row['manufacturer_hex']==bytes([kind,238,255]).hex()
    assert not row['connected_to_this_host']


def test_trainer_same_service_and_click_are_not_mistaken_for_play():
    for kind in (1,7,8,9,10,11):
        adv=advertisement(kind);adv.service_uuids=['00000001-19ca-4651-86e5-fa29dcdd09d1']
        assert identify(device(),adv,'hci0') is None
    adv=advertisement();adv.manufacturer_data={0x094A:b''}
    assert identify(device(),adv,'hci0') is None


class Client:
    instances=[]
    fail_read=False
    def __init__(self,*args,**kwargs):
        self.is_connected=False;self.disconnected=False;self.reads=[]
        self.services=[SimpleNamespace(uuid=str_uuid(0x180A),characteristics=[
            SimpleNamespace(uuid=str_uuid(0x2A26),properties=['read']),
            SimpleNamespace(uuid=str_uuid(0x2A19),properties=['read']),
            SimpleNamespace(uuid='00000003-19ca-4651-86e5-fa29dcdd09d1',properties=['write'])])]
        self.instances.append(self)
    async def connect(self):self.is_connected=True
    async def read_gatt_char(self,char):
        self.reads.append(char.uuid)
        if self.fail_read:raise RuntimeError('read failed')
        return b'2.0.1\0' if char.uuid==str_uuid(0x2A26) else b'\x4b'
    async def disconnect(self):self.is_connected=False;self.disconnected=True


def str_uuid(short):
    from uuid import UUID
    return str(UUID(bytes=bluetooth_uuid(short)))


def test_inspection_only_reads_standard_values_and_always_disconnects():
    result=asyncio.run(inspect_device(device(),'hci0',1,Client))
    assert result['firmware']=='2.0.1' and result['battery_percent']==75 and not result['errors']
    client=Client.instances[-1]
    assert client.disconnected and len(client.reads)==2
    Client.fail_read=True
    try:
        result=asyncio.run(inspect_device(device(),'hci0',1,Client))
        assert result['errors'] and Client.instances[-1].disconnected
    finally:Client.fail_read=False


def test_scan_does_not_connect_and_inspection_skips_existing_connections(monkeypatch):
    rows={1:(device(),advertisement(3)),2:(device('11:22:33:44:55:66',True),advertisement(2))}
    class Scanner:
        @staticmethod
        async def discover(**kwargs):
            assert kwargs['bluez']=={'adapter':'hci0'}
            return rows
    monkeypatch.setitem(sys.modules,'bleak',SimpleNamespace(BleakClient=Client,BleakScanner=Scanner))
    Client.instances=[]
    result=asyncio.run(discover(timeout=.1))
    assert len(result['devices'])==2 and not Client.instances
    result=asyncio.run(discover(timeout=1,inspect=True))
    assert len(Client.instances)==1 and Client.instances[0].disconnected
    assert 'inspection_skipped' in result['devices'][1]
    result=asyncio.run(discover(timeout=.1,address='00:00:00:00:00:00'))
    assert result['errors'] and not result['devices']


def test_controller_cli_saves_evidence_without_entering_trainer_run(tmp_path,monkeypatch):
    from ftms56.cli import main
    monkeypatch.setattr('importlib.metadata.version',lambda _:'3.0.2')
    async def scan(*args):
        assert args==(.5,'hci1',False,None)
        return {'devices':[],'errors':[]}
    monkeypatch.setattr('ftms56.controllers.discover',scan)
    path=tmp_path/'controllers.json'
    assert main(['controllers-discover','--timeout','.5','--ble-adapter','hci1','--output',str(path)])==0
    assert json.loads(path.read_text())=={'devices':[],'errors':[]}


def test_inspection_with_many_advertisers_requires_an_explicit_address(monkeypatch):
    class Scanner:
        @staticmethod
        async def discover(**kwargs):
            return {i:(device(f'AA:BB:CC:DD:EE:{i:02X}'),advertisement(3)) for i in range(3)}
    monkeypatch.setitem(sys.modules,'bleak',SimpleNamespace(BleakClient=Client,BleakScanner=Scanner))
    Client.instances=[]
    result=asyncio.run(discover(inspect=True))
    assert len(result['devices'])==3 and result['errors']
    assert not Client.instances


def test_adapter_inventory_reports_kernel_only_and_requires_distinct_addresses():
    from ftms56.controllers import adapter_inventory,peripheral_pair
    def radio(address):
        return {'org.bluez.Adapter1':{'Address':address,'Powered':True},
                'org.bluez.GattManager1':{},'org.bluez.LEAdvertisingManager1':{'SupportedInstances':4,'ActiveInstances':0}}
    inventory=adapter_inventory({'/org/bluez/hci0':radio('11:22:33:44:55:66'),
                                 '/org/bluez/hci1':radio('AA:BB:CC:DD:EE:FF')},['hci0','hci1','hci2'])
    assert inventory['kernel_only_adapters']==['hci2']
    pair=peripheral_pair(inventory,'11:22:33:44:55:66','hci1')
    assert pair['right']['address']=='AA:BB:CC:DD:EE:FF' and pair['connection_test_required']
    with pytest.raises(ValueError):peripheral_pair(inventory,'hci1','hci1')
    inventory['adapters'][1]['address']='11:22:33:44:55:66'
    with pytest.raises(ValueError):peripheral_pair(inventory,'hci0','hci1')


def test_peripheral_pair_rejects_missing_offline_and_full_radios():
    from ftms56.controllers import peripheral_pair
    row=dict(adapter='hci0',address='AA:BB:CC:DD:EE:FF',powered=True,gatt_server=True,
             advertising_instances=4,active_advertisements=0)
    for field,value in [('powered',False),('gatt_server',False),('advertising_instances',0),('active_advertisements',4)]:
        inventory={'adapters':[dict(row,**{field:value})]}
        with pytest.raises(ValueError):peripheral_pair(inventory,'hci0','hci2')


def test_bluez_supported_instances_means_available_not_total():
    from ftms56.controllers import adapter_inventory,peripheral_pair
    def radio(address):
        return {'org.bluez.Adapter1':{'Address':address,'Powered':True},
                'org.bluez.GattManager1':{},'org.bluez.LEAdvertisingManager1':{'SupportedInstances':1,'ActiveInstances':3}}
    inventory=adapter_inventory({'/org/bluez/hci1':radio('AA:BB:CC:DD:EE:01'),
                                 '/org/bluez/hci2':radio('AA:BB:CC:DD:EE:02')})
    assert inventory['adapters'][0]['advertising_instances']==4
    assert inventory['adapters'][0]['available_advertisements']==1
    assert peripheral_pair(inventory,'hci1','hci2')['connection_test_required']


def test_persistent_adapter_address_follows_enumeration_and_fails_closed(monkeypatch):
    import asyncio
    import pytest
    from ftms56 import controllers

    async def run():
        rows=[{'address':'00:1A:7D:DA:71:15','adapter':'hci1','powered':True}]
        async def inventory():return {'adapters':rows}
        monkeypatch.setattr(controllers,'discover_adapters',inventory)
        assert await controllers.resolve_adapter('hci0')=='hci0'
        assert await controllers.resolve_adapter('00:1a:7d:da:71:15')=='hci1'
        rows[0]['adapter']='hci3'
        assert await controllers.resolve_adapter('00:1A:7D:DA:71:15')=='hci3'
        rows[0]['powered']=False
        with pytest.raises(ValueError):await controllers.resolve_adapter('00:1A:7D:DA:71:15')
        rows[0]['powered']=True;rows.append(dict(rows[0]))
        with pytest.raises(ValueError):await controllers.resolve_adapter('00:1A:7D:DA:71:15')
        rows.clear()
        with pytest.raises(ValueError):await controllers.resolve_adapter('00:1A:7D:DA:71:15')
    asyncio.run(run())
