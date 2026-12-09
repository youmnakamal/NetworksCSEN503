"""
scripts/benchmark.py   (owner: Person 4)

Measures how fast the chat server delivers messages, using "bot" clients.

  1. Start the server in one window:           python server/server.py
  2. Run this in another window:               python scripts/benchmark.py --protocol json --clients 2

What is measured
  latency     time from "bot A sends" until "bot B receives" (milliseconds). Sender and
              receiver run in THIS program, so they share one clock and the numbers are exact.
  throughput  messages delivered per second.
  frame size  average UTF-8 bytes of the application payload (not TCP/WebSocket overhead) (JSON vs TEXT protocol).
  loss        messages that never arrived (should be 0).

Examples (these produce the numbers for the performance section of the report)
  python scripts/benchmark.py --protocol json --clients 2
  python scripts/benchmark.py --protocol text --clients 2              (protocol comparison)
  python scripts/benchmark.py --protocol json --clients 4              (scalability: 2, 4, 8 bots)
  python scripts/benchmark.py --protocol json --clients 4 --mode group (group chat vs private chat)
  python scripts/benchmark.py --protocol json --host 192.168.1.23 --label wifi-near   (from another laptop)

Database comparison (persistent file vs memory only): restart the server with
  PowerShell:   $env:CHAT_DB=":memory:" ; python server/server.py
and run the same benchmark again with --label memory-db.

Every run is saved as a JSON file in docs/benchmarks/ and printed as a table.
"""
import argparse
import asyncio
import json
import math
import platform
import statistics
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "server"))

from protocols import CODECS                      # noqa: E402
from websockets.asyncio.client import connect     # noqa: E402


class Recorder:
    """Collects timestamps shared by all bots."""

    def __init__(self, expected):
        self.expected = expected
        self.sent_at = {}                  # (sender, message id) -> time it was sent
        self.latencies_ms = []
        self.delivery_keys = set()
        self.duplicates = 0
        self.first_send = None
        self.last_delivery = None
        self.sent_frames = 0
        self.sent_bytes = 0
        self.received_frames = 0
        self.received_bytes = 0
        self.done = asyncio.Event()

    def sent(self, sender, msg_id, when, size):
        self.sent_at[(sender, msg_id)] = when
        if self.first_send is None:
            self.first_send = when
        self.sent_frames += 1
        self.sent_bytes += size

    def delivered(self, sender, msg_id, recipient, when, size):
        started = self.sent_at.get((sender, msg_id))
        if started is None:
            return
        key = (sender, msg_id, recipient)
        if key in self.delivery_keys:
            self.duplicates += 1
            return
        self.delivery_keys.add(key)
        self.latencies_ms.append((when - started) * 1000)
        self.last_delivery = when
        self.received_frames += 1
        self.received_bytes += size
        if len(self.latencies_ms) >= self.expected:
            self.done.set()


class Bot:
    def __init__(self, name, codec, url, recorder):
        self.name, self.codec, self.url, self.recorder = name, codec, url, recorder
        self.ws = None
        self.listener = None

    async def send(self, msg):
        text = self.codec.encode_client(msg)
        await self.ws.send(text)
        return len(text.encode("utf-8"))

    async def wait_for(self, type_name):
        while True:
            msg = self.codec.decode_server(await self.ws.recv())
            if msg["type"] == type_name:
                return msg
            if msg["type"] == "error":
                raise RuntimeError(msg["error"])

    async def start(self, group=None):
        self.ws = await connect(self.url)
        await self.send({"type": "register", "username": self.name, "password": "benchmark1"})
        await self.wait_for("login_ok")
        if group:
            await self.send({"type": "group_join", "group": group})
            await self.wait_for("group_joined")
        self.listener = asyncio.create_task(self.listen())

    async def listen(self):
        try:
            async for raw in self.ws:
                now = time.perf_counter()
                msg = self.codec.decode_server(raw)
                if msg["type"] in ("chat", "group_chat") and msg["from"] != self.name:
                    self.recorder.delivered(msg["from"], msg["id"], self.name, now, len(raw.encode("utf-8")))
        except Exception:
            pass

    async def stop(self):
        if self.listener:
            self.listener.cancel()
        try:
            await self.ws.close()
        except Exception:
            pass


def percentile(sorted_values, p):
    if not sorted_values:
        return 0.0
    index = max(0, math.ceil(p / 100 * len(sorted_values)) - 1)
    return sorted_values[index]


async def run(args):
    if args.clients < 2:
        sys.exit("--clients must be at least 2")
    codec = CODECS[args.protocol]
    url = f"ws://{args.host}:{args.port}/{args.protocol}"
    run_id = uuid.uuid4().hex[:6]
    n = args.clients
    expected = n * args.count if args.mode == "dm" else n * args.count * (n - 1)

    recorder = Recorder(expected)
    bots = [Bot(f"bm{run_id}{i}", codec, url, recorder) for i in range(n)]
    group = f"g{run_id}" if args.mode == "group" else None

    print(f"Connecting {n} bots to {url} ...")
    for bot in bots:                       # one after the other: everybody has joined before sending starts
        await bot.start(group)

    payload = "x" * args.size

    async def sender(index, bot):
        for _ in range(args.count):
            msg_id = uuid.uuid4().hex[:16]
            if args.mode == "dm":
                frame = {"type": "chat", "id": msg_id, "to": bots[(index + 1) % n].name, "text": payload}
            else:
                frame = {"type": "group_chat", "id": msg_id, "group": group, "text": payload}
            when = time.perf_counter()
            size = len(codec.encode_client(frame).encode("utf-8"))
            recorder.sent(bot.name, msg_id, when, size)
            await bot.send(frame)
            await asyncio.sleep(args.interval / 1000)

    print(f"Sending {n * args.count} messages ({args.mode} mode, {args.protocol} protocol) ...")
    await asyncio.gather(*(sender(i, b) for i, b in enumerate(bots)))
    try:
        await asyncio.wait_for(recorder.done.wait(), timeout=args.timeout)
    except asyncio.TimeoutError:
        print("Timed out waiting for the remaining messages (they count as lost).")
    for bot in bots:
        await bot.stop()

    lat = sorted(recorder.latencies_ms)
    received = len(lat)
    elapsed = (recorder.last_delivery - recorder.first_send) if received and recorder.first_send else 0
    result = {
        "label": args.label,
        "protocol": args.protocol,
        "mode": args.mode,
        "clients": n,
        "messages_sent": n * args.count,
        "payload_chars": args.size,
        "interval_ms": args.interval,
        "deliveries_expected": expected,
        "deliveries_received": received,
        "lost": expected - received,
        "duplicates": recorder.duplicates,
        "latency_ms": {
            "min": round(lat[0], 3) if lat else None,
            "mean": round(statistics.mean(lat), 3) if lat else None,
            "median": round(statistics.median(lat), 3) if lat else None,
            "p95": round(percentile(lat, 95), 3) if lat else None,
            "max": round(lat[-1], 3) if lat else None,
        },
        "throughput_deliveries_per_s": round(received / elapsed, 1) if elapsed else None,
        "avg_frame_bytes_sent": round(recorder.sent_bytes / recorder.sent_frames, 1) if recorder.sent_frames else None,
        "avg_frame_bytes_received": round(recorder.received_bytes / recorder.received_frames, 1) if recorder.received_frames else None,
        "server": f"{args.host}:{args.port}",
        "python": platform.python_version(),
        "timestamp": datetime.now().isoformat(timespec="seconds"),
    }

    out_dir = ROOT / "docs" / "benchmarks"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / f"{args.label}_{args.protocol}_{args.mode}_{n}c.json"
    out_file.write_text(json.dumps(result, indent=2), encoding="utf-8")

    print()
    print(f"Result ({args.label}: {args.protocol}, {args.mode}, {n} clients)")
    print(f"  delivered      {received} / {expected}   (lost: {expected - received})")
    for key, value in result["latency_ms"].items():
        print(f"  latency {key:<7}{value} ms")
    print(f"  throughput     {result['throughput_deliveries_per_s']} deliveries/s")
    print(f"  frame size     sent {result['avg_frame_bytes_sent']} B, received {result['avg_frame_bytes_received']} B")
    print(f"  saved to       {out_file.relative_to(ROOT)}")


def main():
    parser = argparse.ArgumentParser(description="Benchmark the chat server")
    parser.add_argument("--host", default="127.0.0.1", help="server address (default: this laptop)")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--protocol", choices=sorted(CODECS), default="json")
    parser.add_argument("--mode", choices=["dm", "group"], default="dm",
                        help="dm: every bot messages the next bot; group: everybody posts to one group")
    parser.add_argument("--clients", type=int, default=2, help="number of bots")
    parser.add_argument("--count", type=int, default=50, help="messages sent by each bot")
    parser.add_argument("--size", type=int, default=20, help="characters per message")
    parser.add_argument("--interval", type=float, default=20, help="pause between a bot's messages, in ms")
    parser.add_argument("--timeout", type=float, default=10, help="seconds to wait for late messages")
    parser.add_argument("--label", default="local", help="name for this measurement, e.g. wifi-near, wifi-far, memory-db")
    asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    main()
