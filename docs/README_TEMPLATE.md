# CSEN503 Real-Time Messaging System

- Team: 
- Person 1: Youmna - 64-18884 - Server and Networking
- Person 2: Aya - 64-22121 - Database and Offline Sync
- Person 3: Layla - 64-15699 - User Interface
- Person 4: Habiba - 64-21931 - Protocols, Testing and Documentation 
- TA: Hana Sharabash.
- One Python server, four browser clients, SQLite storage.
- Run from repository root (Windows PowerShell):
  - `python -m venv venv`
  - `venv\Scripts\Activate.ps1`
  - `pip install -r requirements.txt`
  - `python server/server.py`
- Join same trusted hotspot, open the printed URL on each phone, register and select JSON or TEXT.
- Statistics: same URL plus `/stats`.
- Tests: `python -m unittest discover -s tests -v`.

## Network and transport
- Wi-Fi/hotspot, laptop IPv4 address and port 8765; TCP provides reliable ordered transport.
- WebSocket maintains bidirectional connections; asyncio serves multiple clients.
- Message IDs, persisted messages, acknowledgments, outbox and cursor-based replay handle reconnects.

## Application protocols
- JSON: named fields, e.g. `{"type":"chat","id":"a1","to":"sara","text":"hi"}`.
- TEXT: positional fields, e.g. `SEND|a1|sara|hi`. Escapes backslashes, pipes and line breaks; both endpoints share field tables.
- Both support register/login, private/group chat, group join, presence, ack, errors and sync. See docs/protocol.md for complete schemas.
- `id` identifies a client message; `mid` is server sequence; `from`, `to` or `group` identify participants; `ts` is timestamp; `text` is content; `since` is replay cursor.
- JSON is self-describing and extensible; TEXT is compact but positional. Both run over WebSocket/TCP.

## Additional features
- Registration/history: salted PBKDF2 hashes, SQLite messages, session tokens; history replay on login. Limits: one active connection per username; no TLS, trusted demo network only.
- Groups: join by name; route to members; stored messages replay on reconnect. Limits: group history behavior follows membership and cursor rules; verify on demo devices.

## Performance
- Setup: [machine, OS, Python, network, host, background conditions]. 50 messages per bot, 20 ASCII characters, 20 ms sending interval; record repetitions.
- Mean sender-to-recipient latency: [actual ms and explanation]. Bots share a monotonic clock.
- JSON vs TEXT: [actual payload bytes/frame and latency; explain field-name overhead].
- Scalability: [2/4/8-client delivery throughput and latency; explain observed trend].
- Additional feature comparison: [4-client private vs group delivery results and interpretation]. Group has three intended recipients per send; compare per-delivery latency and throughput, not equal send counts as equal delivery load.
- Raw measurements: docs/benchmarks/; script: scripts/benchmark.py. [Insert compact actual results table].

## Validation and contributions
- [Actual test count and manual demo results; do not claim tests not performed].
- Person 1: server; Person 2: database; Person 3: UI; Person 4: codecs, benchmarks, documentation.
- [Describe actual contributions, LLM assistance, and validation honestly].
