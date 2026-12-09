"""Original Play wire protocol, implemented from the published protocol facts.

References: MAKINOLO's Zwift Play protocol description and the observations in
controller-proxy-plan.md. No reference implementation code is incorporated.
"""
from .protocol import ProtocolError
from .zwift import read_varint, varint

RIDEON = b'RideOn'


class Session:
    """One ephemeral P-256 key pair; no session material is persisted or logged."""
    def __init__(self):
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
        self.private = ec.generate_private_key(ec.SECP256R1())
        self.public = self.private.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)[1:]
        self.cipher = None
        self.prefix = None

    def establish(self, peer, *, peripheral):
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.hazmat.primitives.kdf.hkdf import HKDF
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.ciphers.aead import AESCCM
        if len(peer) != 64:
            raise ProtocolError('Play public key must contain 64 bytes')
        key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), b'\x04'+peer)
        secret = self.private.exchange(ec.ECDH(), key)
        salt = self.public+peer if peripheral else peer+self.public
        # The legacy profile uses empty HKDF info; not the newer Ride handshake.
        material = HKDF(hashes.SHA256(), 36, salt, b'').derive(secret)
        self.cipher, self.prefix = AESCCM(material[:32], tag_length=4), material[32:]

    def decrypt(self, frame):
        if self.cipher is None or len(frame) < 9:
            raise ProtocolError('Play encrypted frame without a session or payload')
        return self.cipher.decrypt(self.prefix+frame[:4], frame[4:], None)

    def encrypt(self, counter, plaintext):
        if self.cipher is None or len(counter) != 4:
            raise ProtocolError('Play encryption requires a session and four counter bytes')
        # Preserve opaque wire-counter bytes. Historical sources disagree about
        # their endian convention; no increment or reinterpretation is needed.
        return counter+self.cipher.encrypt(self.prefix+counter, plaintext, None)


class Endpoint:
    """One independently keyed endpoint with its own transmit counter."""
    def __init__(self):
        self.session=Session()
        self.counter=0
        self.ready=False

    def hello(self):
        return RIDEON+b'\x01\x02'+self.session.public

    def accept_host(self,value):
        if len(value)!=72 or value[:6]!=RIDEON:
            raise ProtocolError('Unexpected virtual Play host handshake')
        self.session.establish(value[8:],peripheral=True)
        self.ready=True
        return RIDEON+b'\x01\x03'+self.session.public

    def accept_device(self,value):
        if len(value)!=72 or value[:6]!=RIDEON:
            raise ProtocolError('Unexpected physical Play handshake')
        self.session.establish(value[8:],peripheral=False)
        self.ready=True

    def decrypt(self,value):
        return self.session.decrypt(value)

    def encrypt(self,plaintext):
        if not self.ready:raise ProtocolError('Play endpoint not established')
        if self.counter>=1<<32:raise ProtocolError('Play transmit counter exhausted')
        counter=self.counter.to_bytes(4,'little')
        self.counter+=1
        return self.session.encrypt(counter,plaintext)


def neutral_buttons(side):
    """Released legacy buttons, no steering or braking; never replay stale input."""
    values={1:int(side=='left'),**{k:1 for k in range(2,8)},8:0,9:0}
    return b'\x07'+b''.join(varint(k<<3)+varint(v) for k,v in values.items())


def slices(message):
    """Yield original protobuf slices, retaining unknown fields and ordering."""
    offset = 0
    while offset < len(message):
        start = offset
        tag, offset = read_varint(message, offset)
        key, wire = tag >> 3, tag & 7
        if key == 0:
            raise ProtocolError('Play protobuf field zero')
        value = None
        if wire == 0:
            value, offset = read_varint(message, offset)
        elif wire in (1, 2, 5):
            size = 8 if wire == 1 else 4
            if wire == 2:
                size, offset = read_varint(message, offset)
            offset += size
        else:
            raise ProtocolError('Unsupported Play protobuf wire type')
        if offset > len(message):
            raise ProtocolError('Truncated Play protobuf field')
        yield key, wire, value, message[start:offset]


def swap_buttons(message, side, *, shift_field=6, threshold=30):
    """Map one independent sample; use ButtonMapper for a live input stream."""
    return ButtonMapper(side, shift_field=shift_field, threshold=threshold).map(message)


def valid_thresholds(press, release):
    return (type(press) is int and type(release) is int and
            1 <= press <= 100 and 0 <= release < press)


class ButtonMapper:
    """Per-controller paddle hysteresis; preserve all unrelated protobuf bytes.

    A held paddle stays held at this layer; the proxy applies pulse/repeat and
    front-shift handling afterward. The small shift button becomes full steering
    toward that side.
    """
    def __init__(self, side, *, shift_field=6, threshold=30, release_threshold=None, fast_release=False):
        if side not in ('left', 'right') or shift_field not in (6, 7):
            raise ValueError('Invalid Play side or shift field')
        if type(threshold) is not int or not 1 <= threshold <= 100:
            raise ValueError('steering threshold must be within 1..100')
        if release_threshold is None:
            release_threshold = threshold * 2 // 3
        if not valid_thresholds(threshold,release_threshold):
            raise ValueError('release threshold must be below the steering threshold')
        if type(fast_release) is not bool:
            raise ValueError('fast_release must be boolean')
        self.fast_release = fast_release
        self.side, self.shift_field = side, shift_field
        self.threshold, self.release_threshold = threshold, release_threshold
        self.reset()

    @property
    def effective_release_threshold(self):
        return self.threshold - 1 if self.fast_release else self.release_threshold

    def reset(self):
        self.pressed = False

    def map(self, message):
        if not message.startswith(b'\x07'):
            return message
        parts = list(slices(message[1:]))
        values = {key:value for key,wire,value,raw in parts if wire == 0}
        if self.shift_field not in values or 8 not in values:
            raise ProtocolError('Incomplete Play button state; cannot swap safely')
        paddle = (values[8] >> 1) ^ -(values[8] & 1)
        # The same signed paddle carries steering and braking. Outward steering
        # is negative on the left, positive on the right; the opposite is brake.
        steer = -paddle if self.side == 'left' else paddle
        if steer >= self.threshold:
            self.pressed = True
        elif steer <= self.effective_release_threshold:
            self.pressed = False
        if steer < 0:
            mapped_paddle = values[8]  # Braking takes precedence over synthetic steering.
        elif values[self.shift_field] == 0:
            mapped_paddle = 199 if self.side == 'left' else 200
        else:
            mapped_paddle = 0
        replacement = {self.shift_field: int(not self.pressed), 8: mapped_paddle}
        return b'\x07'+b''.join(varint(key << 3)+varint(replacement[key])
                                 if key in replacement and wire == 0 else raw
                                 for key,wire,value,raw in parts)
