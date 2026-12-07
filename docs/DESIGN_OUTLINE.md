# Design document outline (turn this into README.md, max 3 pages, bullets only)

The spec asks for: bullet points, 3 pages, single-spaced, font 11-12, PDF.
Print the README to PDF, commit the PDF to the repo.
Replace every `[...]` below with your real information, and delete lines that do not apply.

---

# CSEN 503 Real-Time Messaging System

  **Team:**
- Person 1: Youmna - 64-18884 - Server and Networking
- Person 2: Aya - 64-22121 - Database and Offline Sync
- Person 3: Layla - 64-15699 - User Interface
- Person 4: Habiba - 64-21931 - Protocols, Testing and Documentation 
- **TA:** Hana Sharabash 
- **Repository:** https://github.com/youmnakamal/NetworksCSEN503

## 1. Overview
* One laptop runs the server (Python, `websockets` library, SQLite); every phone is a client in a mobile web page (HTML/CSS/JavaScript).
* Features: private chat, group chat, registration and login, persistent history on any device, offline sync, live server statistics.

## 2. Design by layer
**Network / link layer**
* All devices join the same Wi-Fi [or a phone hotspot]; the laptop's IPv4 address is read with `ipconfig` (the server prints it at start-up).
* Phones reach the laptop at `http://<laptop-ip>:8765`. [firewall rule / network profile "Private" - what you had to configure]
* Observation: 
- When switching from home Wi-Fi to a mobile hotspot, the server's IPv4 address may change.
- Clients must connect using the new IPv4 address.
- No changes to the application code are required.

**Transport layer**
* WebSocket over TCP, port 8765: one long-lived, reliable, ordered, bi-directional connection per phone.
* The server handles all phones at once with asyncio (one `handler` coroutine per connection).
* A closed or lost connection only removes that phone (`try / except / finally`); the others continue.
* Reliability on top of TCP: message ids + database + outbox give no loss and no duplicates even when a connection dies mid-message.
* Keep-alive: [default WebSocket ping settings; confirm disconnect detection timing].

**Application layer**
* Two protocols, same messages (see `docs/protocol.md`): **JSON** (`/json`) and **TEXT** (`/text`, custom `COMMAND|field|field`).
* A codec per protocol (`server/protocols.py`, `client/protocol.js`) means the server logic is identical for both; JSON and TEXT phones can chat together.
* Message encapsulation: [one sentence on the fields: type, id, mid, from, to/group, ts, text].
* Offline sync: phone remembers the last message number (`cursor`); on reconnect the server replays everything newer; the page reconnects automatically.
* Real-time statistics: `http://<laptop-ip>:8765/stats` (active connections, users, messages per second, bytes, per protocol).

## 3. Additional functionality
**A. Registration and persistent storage (SQLite)**
* Tables: `users` (salted PBKDF2 password hash), `tokens`, `group_members`, `messages` (with unique `(sender, client_id)`).
* A new phone logs in with `since = 0` and receives the full history; a returning phone receives only what it missed.
* [Comparison for this feature: file database vs `:memory:` database - see section 4.]

**B. Group chat**
* A group is created by the first member who joins; messages go to all members; a new member receives the group's history.
* [Comparison: private chat vs group chat - see section 4.]

## 4. Performance evaluation
Setup: [laptop model, Wi-Fi or hotspot, phone models, number of devices]. Tool: `scripts/benchmark.py` (bots) and the round-trip time shown in the page footer (real phones).

| Metric | Result | How measured |
|---|---|---|
| 1. Latency (mean / median / p95) | [ms] | benchmark, 2 bots, 50 msgs each, laptop loopback |
| 2. Protocol comparison JSON vs TEXT | [ms and bytes per frame] | benchmark `--protocol json` vs `text` |
| 3. Network conditions: near vs far from the access point | [ms] | page footer RTT on a phone, 20 messages each |
| 4. Scalability 2 / 4 / 8 clients | [ms, msgs/s] | benchmark `--clients 2/4/8` |
| 5. Extra-feature comparison (file DB vs memory DB, or private vs group) | [ms] | benchmark with `CHAT_DB=:memory:`, or `--mode group` |

* Paste the output of `python scripts/summarize_benchmarks.py` here (1 small table).
* [3 bullets: what the numbers show and why - e.g. TEXT frames are smaller because field names are not repeated; latency grows with the number of recipients in a group.]

## 5. Testing
* `python -m unittest discover -s tests -v` runs [N] automatic tests: database, protocols, server logic (fake phones).
* Manual tests: [two phones, one turned off Wi-Fi then on again - missed messages appeared without refresh; one phone closed - others unaffected].

## 6. Team contributions
* [Person 1]: server and networking (`server/server.py`, stats page, tests)
* [Person 2]: database, registration/login, offline sync (`server/database.py`, `tests/test_database.py`)
* [Person 3]: phone user interface (`client/index.html`, `style.css`, `app.js`)
* [Person 4]: protocols, benchmarks, documentation (`server/protocols.py`, `client/protocol.js`, `scripts/`, `docs/`)
* Use of LLMs: [say honestly which parts were generated with help and how you checked and understood them.]

## 7. Limitations and future work
* [3 bullets - see "Known limitations" in `docs/protocol.md`; e.g. no TLS encryption, one session per user.]
