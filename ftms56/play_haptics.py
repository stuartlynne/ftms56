"""Match locally issued shift feedback to the observed Zwift confirmation.

Captured on Play 1.3.1, 2026-11-19: successful shifts use this custom
waveform. Connection pattern 0x48 and gear-limit pattern 0x20 are distinct
and must pass through, as must any unrecognized command.
"""
from collections import OrderedDict

SHIFT_BUZZ = bytes.fromhex('12120c0a0a08021000220400646400')
# Local feedback: maximum documented amplitude, four active samples instead
# of Zwift's two at 100. Keep SHIFT_BUZZ unchanged for matching incoming replies.
LOCAL_SHIFT_BUZZ = bytes.fromhex('12120e0a0c080210002206007f7f7f7f00')


def shift_key(event):
    return event.get('token') or f"event:{event['id']}"


class ShiftHaptics:
    def __init__(self):
        self.rows = OrderedDict()

    def clear(self):
        self.rows.clear()

    def prune(self, now):
        for key, row in list(self.rows.items()):
            if now - row['created'] > 5:
                del self.rows[key]
        while len(self.rows) > 128:
            self.rows.popitem(last=False)

    def row(self, side, key, now):
        self.prune(now)
        return self.rows.setdefault((side, key), dict(created=now, sent=None, local=False, feedback=False))

    def sent(self, side, key, now):
        self.row(side, key, now)['sent'] = now

    def local(self, side, key, now):
        row = self.row(side, key, now)
        if row['local'] or row['feedback']:
            return False
        row['local'] = True
        return True

    def failed(self, side, key):
        row = self.rows.get((side, key))
        if row:
            row['local'] = False

    def suppress(self, side, payload, now):
        self.prune(now)
        if payload != SHIFT_BUZZ:
            return False
        candidates = [row for (s, _), row in self.rows.items()
                      if s == side and row['sent'] is not None and not row['feedback']
                      and 0 <= now-row['sent'] <= 2]
        if not candidates:
            return False
        row = min(candidates, key=lambda r: r['sent'])
        row['feedback'] = True
        return row['local']
