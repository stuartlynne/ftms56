"""FC82 controller protocol and native Play-to-Ride input translation.

Protocol facts: VoltageSolutions/GameControllerForZwift's zwift-protocol and
button-reference documents; native field identities verified in our Play tests.
No reference implementation code or captured physical device identity is used.
"""

from .protocol import ProtocolError, Z_TX, Z_ASYNC
from .zwift import fields, integer, uint_field as u, bytes_field as b


def keypad(states):
    """Combine processed Play states; preserve each side's navigation and paddle."""
    pressed = 0
    analog = []
    for side, location in (("left", 0), ("right", 1)):
        state = states.get(side, {})
        masks = ({2: 2, 3: 1, 4: 4, 5: 8, 6: 0x100, 7: 0x800}
                 if side == 'left' else
                 {2: 0x40, 3: 0x80, 4: 0x10, 5: 0x20, 6: 0x1000, 7: 0x8000})
        for field, mask in masks.items():
            if state.get(field, 1) == 0:
                pressed |= mask
        raw = state.get(8, 0)
        value = max(-100, min(100, (raw >> 1) ^ -(raw & 1)))
        analog.append(b(3, u(1, location) + u(2, (value << 1) ^ (value >> 31))))
    return b'\x23' + u(1, (~pressed) & 0xffffffff) + b''.join(analog)


def play_state(message, side):
    if not message or message[0] != 7:
        return None
    values = fields(message[1:])
    if any(type(values.get(k)) is not int for k in range(1, 9)):
        raise ProtocolError('Incomplete Play input')
    if values[1] != int(side == 'left'):
        raise ProtocolError('Play side mismatch')
    return values


class RideProtocol:
    def __init__(self, combined=False):
        self.ready = False
        self.battery = 100
        self.combined = combined

    def write(self, value):
        if value.startswith(b'RideOn'):
            if len(value) != 8 or value[6] != 2:
                raise ProtocolError('Unsupported FC82 handshake version')
            self.ready = True
            status = b'\x2a' + u(1, 3) + b(2, b(4, b'RIDE_ON(0)\0'))
            version = b'\x02\x03' if self.combined else b'\x02\x00'
            return [(Z_TX, b'RideOn' + version), (Z_ASYNC, status)]
        if not self.ready:
            raise ProtocolError('FC82 handshake required')
        if not value or value[0] != 0:
            return []
        object_id = integer(fields(value[1:]), 1)
        if object_id == 0:
            # Preserve the working FC82 identity layout and bounded field sizes.
            # In particular DevInfo is wrapped, firmware is four bytes, and the
            # serial/UID use the tested 15/12-character forms.
            capabilities = b(8, u(1, 2) + u(2, 1))
            if self.combined:
                capabilities = b(8, u(1, 1) + u(2, 20)) + capabilities
            page = (u(1, 515) + b(2, b'\x00\x00\x01\x01')
                    + b(3, b'vKICKR BIKE' if self.combined else b'Zwift Ride')
                    + b(6, b'0B-5050256C669C') + b(7, b'B.0')
                    + capabilities)
            if not self.combined:
                page += u(9, 1) + u(10, 8) + b(11, b'5050256C669C')
            data = b(1, page)
        elif object_id == 16:
            data = u(1, 0)
        elif object_id == 1024:
            data = u(1, 0xffff) + u(2, 3)
        elif object_id == 771:
            data = u(1, 0) + u(2, self.battery) + u(3, 0) + u(4, 0)
        else:
            return []
        return [(Z_TX, b'\x3c' + u(1, object_id) + b(2, data))]
