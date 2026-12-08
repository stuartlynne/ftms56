from ftms56.play_haptics import ShiftHaptics, SHIFT_BUZZ, LOCAL_SHIFT_BUZZ

CONNECTION_BUZZ = bytes.fromhex('1212080a06080210001848')
LIMIT_BUZZ = bytes.fromhex('1212080a06080210001820')


def test_local_waveform_is_stronger_without_changing_confirmation_matching():
    from ftms56.zwift import fields
    def parameters(packet):return fields(fields(fields(packet[1:])[2])[1])
    assert LOCAL_SHIFT_BUZZ[0]==0x12
    assert parameters(LOCAL_SHIFT_BUZZ)=={1:2,2:0,4:bytes([0,127,127,127,127,0])}
    assert parameters(SHIFT_BUZZ)=={1:2,2:0,4:bytes([0,100,100,0])}
    h=ShiftHaptics();h.sent('left','one',1);h.local('left','one',1.01)
    assert not h.suppress('left',LOCAL_SHIFT_BUZZ,1.1)
    assert h.suppress('left',SHIFT_BUZZ,1.2)


def test_only_matching_short_confirmation_is_consumed_once():
    h=ShiftHaptics()
    h.sent('right','one',1)
    assert h.local('right','one',1.01)
    assert not h.local('right','one',1.02)
    for packet in (CONNECTION_BUZZ,LIMIT_BUZZ,SHIFT_BUZZ+b'\0',b'other'):
        assert not h.suppress('right',packet,1.1)
    assert not h.suppress('left',SHIFT_BUZZ,1.1)
    assert h.suppress('right',SHIFT_BUZZ,1.2)
    assert not h.suppress('right',SHIFT_BUZZ,1.3)


def test_provisional_buzz_does_not_consume_feedback_until_committed():
    h=ShiftHaptics()
    assert h.local('left','discarded',1)
    assert not h.suppress('left',SHIFT_BUZZ,1.1)
    h.sent('left','real',1.2)
    assert h.local('left','real',1.21)
    assert h.suppress('left',SHIFT_BUZZ,1.3)
    h.sent('left','discarded',1.4)
    assert h.suppress('left',SHIFT_BUZZ,1.5)


def test_failed_disabled_or_late_feedback_passes_through():
    h=ShiftHaptics()
    h.sent('left','one',1)
    assert h.local('left','one',1.01)
    h.failed('left','one')
    assert not h.suppress('left',SHIFT_BUZZ,1.1)
    assert not h.local('left','one',1.2)  # Host feedback already delivered.
    h.sent('left','two',2);assert h.local('left','two',2.01)
    assert not h.suppress('left',SHIFT_BUZZ,4.1)
    h.clear()
    assert not h.suppress('left',SHIFT_BUZZ,4.2)


def test_unpredicted_shift_keeps_its_feedback_before_predicted_shift():
    h=ShiftHaptics()
    h.sent('right','unpredicted',1)
    h.sent('right','predicted',1.1);h.local('right','predicted',1.11)
    assert not h.suppress('right',SHIFT_BUZZ,1.2)
    assert h.suppress('right',SHIFT_BUZZ,1.3)
