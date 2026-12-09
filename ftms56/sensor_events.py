"""Bounded, independent-reader sensor history; never a latest-RR snapshot queue."""

from collections import deque
import re
import time
from uuid import uuid4


class SensorEvents:
    def __init__(self, capacity=4096):
        self.epoch = str(uuid4())
        self.sequence = 0
        self.events = deque(maxlen=capacity)

    def append(self, source, device_id, session, uuid, data, values, now):
        self.sequence += 1
        self.events.append(
            dict(
                seq=str(self.sequence),
                source=source,
                device_id=device_id,
                session=session,
                received_monotonic_s=now,
                received_unix_s=time.time(),
                characteristic=uuid.hex(),
                raw_hex=data.hex(),
                values=values,
            )
        )

    def read(self, epoch=None, after="0", limit=256):
        if (
            not isinstance(after, str)
            or not re.fullmatch(r"0|[1-9][0-9]{0,18}", after)
            or int(after) > (1 << 63) - 1
        ):
            raise ValueError("after must be a nonnegative 64-bit decimal string")
        if type(limit) is not int or not 1 <= limit <= 512:
            raise ValueError("limit must be within 1..512")
        if epoch is not None and (not isinstance(epoch, str) or len(epoch) > 64):
            raise ValueError("invalid epoch")
        reset = epoch is not None and epoch != self.epoch
        cursor = 0 if reset else int(after)
        if cursor > self.sequence:
            raise ValueError("cursor is ahead of this stream; check epoch")
        oldest = int(self.events[0]["seq"]) if self.events else self.sequence + 1
        dropped = max(0, oldest - cursor - 1)
        rows = [v for v in self.events if int(v["seq"]) > cursor][:limit]
        last = rows[-1]["seq"] if rows else str(cursor)
        return dict(
            epoch=self.epoch,
            events=rows,
            last_seq=last,
            latest_seq=str(self.sequence),
            oldest_seq=str(oldest),
            reset=reset,
            dropped=dropped,
            more=int(last) < self.sequence,
            served_monotonic_s=time.monotonic(),
        )
