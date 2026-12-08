"""Partial discovery failures must not hide the other transport."""

from ftms56.discovery import collect


def test_discover_both_transports_and_deduplicate_interfaces(monkeypatch):
    monkeypatch.setattr("importlib.metadata.version", lambda _: "3.0.2")
    row = dict(name="Wahoo KICKR", address="192.0.2.10", port=36866, txt={"serial-number":"trainer"})
    monkeypatch.setattr("ftms56.avahi.discover", lambda _: [row, row])
    async def ble(*args):
        return [dict(name="Wahoo KICKR", address="aa:bb:cc:dd:ee:ff", rssi=-70)]
    monkeypatch.setattr("ftms56.ble.discover", ble)
    result = collect()
    assert len(result["devices"]) == 2
    assert result["devices"][0]["id"] == "tcp:192.0.2.10:36866"
    assert result["devices"][1]["id"] == "ble:hci0:AA:BB:CC:DD:EE:FF"
    assert not result["errors"]


def test_ble_failure_keeps_dircon_results(monkeypatch):
    monkeypatch.setattr("importlib.metadata.version", lambda _: "3.0.2")
    monkeypatch.setattr("ftms56.avahi.discover", lambda _: [dict(name="Trainer", address="192.0.2.10", port=36866, txt={})])
    async def failed(*args):
        raise RuntimeError("Bluetooth powered off")
    monkeypatch.setattr("ftms56.ble.discover", failed)
    result = collect()
    assert result["devices"][0]["transport"] == "tcp"
    assert "Bluetooth powered off" in result["errors"][0]


def test_dircon_failure_keeps_ble_results(monkeypatch):
    monkeypatch.setattr("importlib.metadata.version", lambda _: "3.0.2")
    def failed(*args):
        raise RuntimeError("Avahi unavailable")
    monkeypatch.setattr("ftms56.avahi.discover", failed)
    async def ble(*args):
        return [dict(name="Trainer", address="AA:BB:CC:DD:EE:FF", rssi=-60)]
    monkeypatch.setattr("ftms56.ble.discover", ble)
    result = collect()
    assert result["devices"][0]["transport"] == "ble"
    assert "Avahi unavailable" in result["errors"][0]


def test_power_meter_scan_uses_cps_without_dircon_and_does_not_auto_pair_as_trainer(monkeypatch):
    monkeypatch.setattr('importlib.metadata.version',lambda _:'3.0.2')
    def unexpected(*_):raise AssertionError('power discovery must not scan DIRCON')
    monkeypatch.setattr('ftms56.avahi.discover',unexpected)
    async def ble(timeout,adapter,power_only=False):
        assert power_only
        return [dict(name='power2max',address='AA:BB:CC:DD:EE:FF',rssi=-60,
                     services=['00001818-0000-1000-8000-00805f9b34fb'])]
    monkeypatch.setattr('ftms56.ble.discover',ble)
    result=collect(kind='power')
    assert not result['errors'] and len(result['devices'])==1
    assert not result['devices'][0]['trainer_candidate']
