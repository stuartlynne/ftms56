"""Translate FC82 protocol 2.3 trainer SETs to the existing 2.0 bridge.

Wire field definitions: BikeControl prop_public/lib/protocol/zp.pb.dart.
This is an independent serializer; it does not copy generated implementation.
"""
from .protocol import ProtocolError
from .zwift import fields, integer, uint_field as u, bytes_field as b


def trainer_set(value):
    """Return (message id, legacy SET, echo payload); reject unsupported fields."""
    if value[:1] != b'\x3f':
        raise ProtocolError('Expected FC82 SET')
    envelope = fields(value[1:])
    message_id = integer(envelope, 2, 0)
    if set(envelope) - {1, 2, 4} or not isinstance(envelope.get(4), bytes):
        raise ProtocolError('Unsupported FC82 SET object')
    params = fields(envelope[4])
    supported = {2, 4, 5, 7, 8, 10, 11, 12, 14}
    if not params or set(params) - supported:
        raise ProtocolError('Unsupported FC82 simulation parameter')
    for key in params:
        value = integer(params, key)
        if not 0 <= value < 2**64:
            raise ProtocolError('Invalid FC82 simulation parameter')
    # We never engage a trainer brake. An explicit brake-off is already
    # satisfied, including when Zwift bundles it with grade and gear ratio.
    if params.get(14, 0) != 0:
        raise ProtocolError('Nonzero FC82 trainer brake is unsupported')
    simulation = b''
    for source, target in ((4, 1), (5, 2), (8, 3), (12, 4)):
        if source in params:
            n = params[source]
            # Both versions use sint32 (zigzag) for wind and grade; keep
            # the encoded integer. Live 0x136 means +155, not +310.
            simulation += u(target, n)
    physical = b''.join(u(target, params[source]) for source, target in
                        ((7, 2), (10, 4), (11, 5)) if source in params)
    legacy = b'\x04'
    if 2 in params: legacy += u(3, params[2])
    if simulation: legacy += b(4, simulation)
    # The bridge uses a physical/simulation update to leave ERG mode.
    if physical or (simulation and 2 not in params): legacy += b(5, physical)
    return message_id, legacy if len(legacy) > 1 else None, envelope[4]


def set_response(message_id, status, payload=None):
    value = b'\x40' + u(1, status) + u(2, message_id)
    if status == 0 and payload is not None:
        value += b(3, b(2, payload))
    return value
