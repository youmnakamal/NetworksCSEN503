# CSEN503 Real-Time Messaging System

Winter 2026 — Real-time local-network messaging using a Python server, mobile browser clients, SQLite and two application-layer message protocols.

## Team responsibilities

| Member | GUC ID | Responsibility |
|---|---|---|
| Youmna | 64-18884 | Server and networking |
| Aya labib | 64-22121 | Database and offline synchronization |
| Layla Sameh | 64-15699 | Mobile interface |
| Habiba Ahmed | 64-21931 | Protocols, testing, benchmarks and documentation |

**TA:** Hana Sharabash

## Setup and run

From the repository root in Windows PowerShell, with Python installed:

```powershell
python -m venv venv
Set-ExecutionPolicy -Scope Process -ExecutionPolicy RemoteSigned
.\venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python server/server.py
```

Connect all phones and the server laptop to the same trusted Wi-Fi or hotspot. Open the URL printed by the server (http://<laptop-ip>:8765) on each phone, register separate accounts and select JSON or TEXT. Allow access on trusted private networks if prompted. Use `ipconfig` to determine the new IPv4 address if the network changes. Open `/stats` on the same server to view statistics; `/stats.json` exposes metric data. Ctrl+C stops the server. Retain `chat.db` to preserve history; do not commit the database or virtual environment.

## Repository structure

- `server/`: server, database and protocol implementations.
- `client/`: HTML, CSS, application JavaScript and client protocol codecs.
- `tests/`: automated tests.
- `scripts/`: benchmark and summary scripts.
- `docs/`: protocol specification, design report, benchmark results and evidence.

## Architecture and protocols

- Wi-Fi provides local connectivity, IP identifies hosts, TCP provides reliable ordered transport, and WebSocket provides persistent bidirectional communication. The asyncio server handles concurrent clients.
- JSON uses named fields, e.g. `{"type":"chat","id":"a1","to":"sara","text":"hi"}`.
- TEXT uses fixed pipe-separated fields, e.g. `SEND|a1|sara|hi`. Backslashes, pipes and line breaks are escaped. Server-to-client messages use their own command formats, such as `CHAT`.
- Both protocols use a common server dictionary representation. Endpoints `/json` and `/text` select the codec. See [protocol specification](docs/protocol.md) for all message types and fields.
- Persistent storage: salted PBKDF2 password hashes, hashed tokens, SQLite storage before acknowledgement, unique sender/client message IDs, pending outbox and cursor-based replay.
- Group chat: membership-based routing and separate chat logs, including replay of missed messages according to membership and cursor rules.
- Limitations: no TLS, one active connection per username, and group history follows membership and cursor rules.

## Validation

```powershell
python -m unittest discover -s tests -v
```

The integrated laptop run passed 46/46 Python tests in 2.288 s. Three independent JavaScript protocol checks passed. The team reported completing four-phone functionality testing.

On the updated server, the final manual check confirmed that live statistics updated automatically without a page reload, the active connection count decreased approximately 10 seconds after the phone entered airplane mode, and the phone reconnected automatically and resumed messaging. The automated suite also passed again (46/46 tests in 2.086 s).

## Performance evaluation

Five runs on the same Windows laptop using localhost (127.0.0.1:8765), with simulated clients. Each bot sent 20 messages of 100 ASCII characters, using the default 20 ms interval. These are loopback measurements, not wireless phone latency measurements.

| Protocol / mode | Bots | Delivered | Mean ms | P95 ms | Deliveries/s | Sent / received payload bytes |
|---|---:|---:|---:|---:|---:|---:|
| JSON direct | 2 | 40/40 | 194.304 | 317.960 | 59.0 | 166 / 210 |
| TEXT direct | 2 | 40/40 | 164.262 | 272.340 | 60.5 | 132 / 158.7 |
| JSON direct | 4 | 80/80 | 750.126 | 2110.794 | 31.3 | 166 / 211 |
| JSON direct | 8 | 160/160 | 1308.042 | 2072.665 | 70.1 | 166 / 211 |
| JSON group | 4 | 240/240 | 529.794 | 913.660 | 180.9 | 173 / 218 |

- All 560 expected deliveries arrived with zero losses and duplicates in the measured runs.
- TEXT reduced outgoing payload size by 20.5% and observed mean latency by 15.5% in the two-bot comparison. One timing run does not establish a universal advantage.
- Mean latency increased with client count and workload. Throughput varied; a specific bottleneck was not isolated.
- Four-bot group chat generated three deliveries per send, so its higher delivery throughput does not establish a higher original-message send rate.

### Reproduce the experiments

Keep the server running in one terminal and activate the environment in another terminal in the repository root:

```powershell
python scripts/benchmark.py --protocol json --clients 2 --count 20 --size 100 --label json-2-clients
python scripts/benchmark.py --protocol text --clients 2 --count 20 --size 100 --label text-2-clients
python scripts/benchmark.py --protocol json --clients 4 --count 20 --size 100 --label json-4-clients
python scripts/benchmark.py --protocol json --clients 8 --count 20 --size 100 --label json-8-clients
python scripts/benchmark.py --protocol json --clients 4 --count 20 --size 100 --mode group --label json-group-4-clients
python scripts/summarize_benchmarks.py
```

Raw measurements are saved under `docs/benchmarks/`. Use different labels for repeated runs to avoid overwriting earlier results. See the [design report](docs/CSEN503_Design_Report.pdf).

AI assistance was used in code and documentation preparation. The team is responsible for validating and explaining the implementation.
