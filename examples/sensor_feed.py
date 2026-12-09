"""Independent dashboard consumer / latency probe; run in the [mcp] environment.

Use an SSH tunnel for a remote bridge (the MCP service binds to loopback).
No BLE discovery, device connections or trainer writes are performed here.
"""

import argparse
import asyncio
import json
import statistics
import time
from collections import deque

from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


async def run(url, period, duration):
    async with streamable_http_client(url) as (reader, writer):
        async with ClientSession(reader, writer) as session:
            await session.initialize()

            async def read(args):
                result = await session.call_tool("sensor_events", args)
                if result.is_error:
                    raise RuntimeError(str(result.content))
                return result.structured_content

            initial = await read({})
            cursor = dict(epoch=initial["epoch"], after_seq=initial["latest_seq"])
            end = time.monotonic() + duration if duration else float("inf")
            timings, counts = deque(maxlen=1000), {}
            while time.monotonic() < end:
                start = time.monotonic()
                page = await read(cursor)
                rtt = time.monotonic() - start
                if page["reset"] or page["dropped"]:
                    print(
                        json.dumps(
                            dict(gap=True, reset=page["reset"], dropped=page["dropped"])
                        ),
                        flush=True,
                    )
                for event in page["events"]:
                    # Both timestamps below use the bridge's monotonic clock.
                    # Adding the full RTT gives a conservative delivery estimate.
                    bound = 1000 * (
                        page["served_monotonic_s"] - event["received_monotonic_s"] + rtt
                    )
                    timings.append(bound)
                    counts[event["source"]] = counts.get(event["source"], 0) + 1
                    print(
                        json.dumps(
                            dict(event, delivery_upper_estimate_ms=round(bound, 2))
                        ),
                        flush=True,
                    )
                cursor = dict(epoch=page["epoch"], after_seq=page["last_seq"])
                if not page["more"]:
                    await asyncio.sleep(max(0, period - (time.monotonic() - start)))
            print(
                json.dumps(
                    dict(
                        counts=counts,
                        latency_note="Bridge receipt to consumer upper estimate; excludes strap/BlueZ/worker latency",
                        median_ms=statistics.median(timings) if timings else None,
                        max_ms=max(timings) if timings else None,
                    )
                ),
                flush=True,
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:36869/_mcp")
    parser.add_argument("--period", type=float, default=0.05)
    parser.add_argument("--duration", type=float, default=60)
    args = parser.parse_args()
    if not 0.02 <= args.period <= 10 or not 0 <= args.duration <= 86400:
        parser.error(
            "period must be .02..10 seconds; duration 0..86400 (0 = continuous)"
        )
    try:
        asyncio.run(run(args.url, args.period, args.duration))
    except KeyboardInterrupt:
        pass
