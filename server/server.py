"""
server/server.py   (owner: Person 1 - server and networking)

Real-time chat server.

How it works (big picture)
  * Every phone opens a WebSocket connection to this laptop on port 8765.
  * The URL path chooses the application-layer protocol:  /json  or  /text
    (see protocols.py). Inside the server all messages are plain dictionaries.
  * The first message from a phone must be "register" or "login".
  * After login the server first REPLAYS every message the phone has missed
    (offline sync), then starts pushing new messages live.
  * Every message is saved in the database (database.py) before it is
    acknowledged, so nothing is lost and a retry never creates a duplicate.
  * The same port also serves the web page (client/ folder) and a live
    statistics page:  http://LAPTOP-IP:8765/stats

Run:   python server/server.py          (from the project folder)
"""
import asyncio
import html
import json
import os
import socket
import time
from collections import deque
from http import HTTPStatus
from pathlib import Path

from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

from database import Database, DatabaseError
from protocols import CODECS, ProtocolError, codec_for_path

HOST = "0.0.0.0"            # accept connections from any device on the network
PORT = 8765
DB_PATH = os.environ.get("CHAT_DB", "chat.db")   # CHAT_DB=:memory: -> database only in RAM
CLIENT_DIR = Path(__file__).resolve().parent.parent / "client"
SYNC_BATCH = 500            # how many missed messages are read from the database at once

# ---------------------------------------------------------------------------
# Shared server state (kept in memory)
# ---------------------------------------------------------------------------
db = None                   # set in main()
clients = {}                # username -> Client, only for logged-in phones

stats = {
    "started_at": time.time(),
    "active_sockets": 0,        # open connections right now (logged in or not)
    "total_connections": 0,     # connections ever opened
    "total_messages": 0,        # chat + group_chat messages saved since the server started
    "frames_in": 0, "bytes_in": 0,
    "frames_out": 0, "bytes_out": 0,
}
# Same numbers split by protocol, to compare JSON and TEXT
by_protocol = {name: {"connections": 0, "frames_in": 0, "bytes_in": 0,
                      "frames_out": 0, "bytes_out": 0} for name in CODECS}
recent_messages = deque()   # timestamps of recent messages (for messages per second)


class Client:
    """One connected phone: its WebSocket, its protocol codec and (after login) its username."""

    def __init__(self, websocket, codec):
        self.websocket = websocket
        self.codec = codec
        self.username = None


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
def error(text, msg_id=""):
    """An error message. msg_id tells the phone WHICH of its messages was rejected."""
    return {"type": "error", "error": text, "id": msg_id or ""}


def to_int(value):
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def count_message():
    stats["total_messages"] += 1
    recent_messages.append(time.time())


def record_in(client, raw):
    size = len(raw) if isinstance(raw, bytes) else len(raw.encode("utf-8"))
    stats["frames_in"] += 1
    stats["bytes_in"] += size
    by_protocol[client.codec.name]["frames_in"] += 1
    by_protocol[client.codec.name]["bytes_in"] += size


async def send(client, data):
    """Send one dictionary to one phone. Never raises: a vanished phone must not break others."""
    try:
        text = client.codec.encode_server(data)
    except ProtocolError as exc:
        print("[encode error]", exc)
        return
    try:
        await client.websocket.send(text)
    except ConnectionClosed:
        return
    size = len(text.encode("utf-8"))
    stats["frames_out"] += 1
    stats["bytes_out"] += size
    by_protocol[client.codec.name]["frames_out"] += 1
    by_protocol[client.codec.name]["bytes_out"] += size


async def broadcast_presence():
    """Tell every logged-in phone who exists, who is online and which groups it belongs to."""
    everyone = db.all_usernames()
    online = sorted(clients)
    await asyncio.gather(*(
        send(c, {"type": "user_list", "users": everyone, "online": online,
                 "groups": db.groups_of(name)})
        for name, c in list(clients.items())
    ))


# ---------------------------------------------------------------------------
# Login, registration and offline sync
# ---------------------------------------------------------------------------
async def complete_login(client, username, token, since):
    """
    1. tell the phone it is logged in,
    2. replay everything it missed (messages with id > since),
    3. register it as online, and only then start live delivery.

    Step 3 happens in the same moment as the last database read (no `await` in between),
    so a message can never fall into a gap between "replay" and "live".
    """
    client.username = username
    await send(client, {"type": "login_ok", "username": username, "token": token})

    # A client that claims to have seen messages we do not have (e.g. chat.db was
    # deleted while testing) is simply given everything again.
    if since > db.max_message_id():
        since = 0

    cursor, total = since, 0
    while True:
        batch = db.messages_since(username, cursor, SYNC_BATCH)
        if not batch:
            break
        for message in batch:
            await send(client, message)
        total += len(batch)
        cursor = batch[-1]["mid"]

    old = clients.get(username)
    clients[username] = client          # <- from now on live messages reach this phone
    if old is not None and old is not client:
        try:
            await old.websocket.close(code=4000, reason="Logged in somewhere else")
        except Exception:
            pass

    await send(client, {"type": "synced", "count": total})
    await broadcast_presence()
    print(f"[login] {username} via {client.codec.name} (replayed {total}, online: {len(clients)})")


async def handle_register(client, msg):
    try:
        username = db.create_user(msg.get("username"), msg.get("password"))
    except DatabaseError as exc:
        await send(client, error(str(exc)))
        return
    await complete_login(client, username, db.new_token(username), 0)


async def handle_login(client, msg):
    since = to_int(msg.get("since"))
    token = msg.get("token")
    if token:                                           # reconnecting phone
        username = db.check_token(msg.get("username"), token)
        if not username:
            await send(client, error("Session expired, please log in again"))
            return
        await complete_login(client, username, token, since)
    else:                                               # normal login with password
        username = db.check_password(msg.get("username"), msg.get("password"))
        if not username:
            await send(client, error("Wrong username or password"))
            return
        await complete_login(client, username, db.new_token(username), since)


# ---------------------------------------------------------------------------
# Chat messages
# ---------------------------------------------------------------------------
async def handle_chat(client, msg):
    """Private message from one user to another."""
    sender = client.username
    recipient = db.find_user(msg.get("to"))
    if recipient is None:
        await send(client, error("There is no user with that name", msg.get("id")))
        return
    if recipient == sender:
        await send(client, error("You cannot message yourself", msg.get("id")))
        return
    try:
        saved, duplicate = db.save_message("chat", msg.get("id"), sender, msg.get("text"),
                                           recipient=recipient)
    except DatabaseError as exc:
        await send(client, error(str(exc), msg.get("id")))
        return

    target = clients.get(recipient)
    if not duplicate:
        count_message()
        if target is not None:
            await send(target, saved)
    await send(client, {"type": "ack", "id": saved["id"], "mid": saved["mid"],
                        "delivered": 1 if target is not None else 0, "duplicate": duplicate})


async def handle_group_join(client, msg):
    """Join a group (it is created if it does not exist yet)."""
    try:
        group, members = db.join_group(msg.get("group"), client.username)
    except DatabaseError as exc:
        await send(client, error(str(exc)))
        return
    await send(client, {"type": "group_joined", "group": group, "members": members})
    for message in db.group_history(group):             # let the new member see the history
        await send(client, message)
    await broadcast_presence()


async def handle_group_chat(client, msg):
    """Message to everybody in a group."""
    sender = client.username
    group = db.find_group(msg.get("group"))
    if group is None or not db.is_member(group, sender):
        await send(client, error("Join the group first", msg.get("id")))
        return
    try:
        saved, duplicate = db.save_message("group_chat", msg.get("id"), sender, msg.get("text"),
                                           group=group)
    except DatabaseError as exc:
        await send(client, error(str(exc), msg.get("id")))
        return

    targets = [clients[m] for m in db.group_members(group) if m != sender and m in clients]
    if not duplicate:
        count_message()
        await asyncio.gather(*(send(t, saved) for t in targets))
    await send(client, {"type": "ack", "id": saved["id"], "mid": saved["mid"],
                        "delivered": len(targets), "duplicate": duplicate})


HANDLERS = {"chat": handle_chat, "group_join": handle_group_join, "group_chat": handle_group_chat}


# ---------------------------------------------------------------------------
# The connection handler: runs once for EVERY connected phone
# ---------------------------------------------------------------------------
async def handler(websocket):
    path = websocket.request.path if getattr(websocket, "request", None) else "/"
    codec = codec_for_path(path)
    if codec is None:
        await websocket.close(code=1008, reason="Unknown protocol: connect to /json or /text")
        return

    client = Client(websocket, codec)
    stats["total_connections"] += 1
    stats["active_sockets"] += 1
    by_protocol[codec.name]["connections"] += 1
    print(f"[connect] {websocket.remote_address} protocol={codec.name}")

    try:
        async for raw in websocket:                     # one loop turn per incoming frame
            record_in(client, raw)
            try:
                msg = codec.decode_client(raw)
            except ProtocolError as exc:                # garbage in: error out, keep the connection
                await send(client, error(str(exc)))
                continue

            kind = msg["type"]
            try:
                if client.username is None:             # not logged in yet
                    if kind == "register":
                        await handle_register(client, msg)
                    elif kind == "login":
                        await handle_login(client, msg)
                    else:
                        await send(client, error("Please log in first"))
                elif kind in HANDLERS:
                    await HANDLERS[kind](client, msg)
                elif kind in ("register", "login"):
                    await send(client, error("You are already logged in"))
                else:
                    await send(client, error(f"Unknown message type: {kind}"))
            except Exception as exc:                    # a bug must never take the server down
                print("[error] while handling", kind, "->", repr(exc))
                await send(client, error("Server error"))
    except ConnectionClosed:
        pass                                            # phone left or lost Wi-Fi: normal
    finally:
        # Runs however the connection ended. Cleans up THIS phone only.
        stats["active_sockets"] -= 1
        if client.username and clients.get(client.username) is client:
            del clients[client.username]
            try:
                await broadcast_presence()
            except Exception as exc:
                print("[error] presence update failed:", repr(exc))
        print(f"[disconnect] {client.username or websocket.remote_address} (online: {len(clients)})")


# ---------------------------------------------------------------------------
# Live statistics:  /stats (web page)  and  /stats.json
# ---------------------------------------------------------------------------
def _avg(total, count):
    return round(total / count, 1) if count else 0


def get_stats():
    now = time.time()
    while recent_messages and now - recent_messages[0] > 10:
        recent_messages.popleft()                       # forget messages older than 10 s
    result = {
        "active_connections": stats["active_sockets"],
        "logged_in_users": ", ".join(sorted(clients)) or "-",
        "registered_users": len(db.all_usernames()),
        "connections_ever": stats["total_connections"],
        "messages_since_start": stats["total_messages"],
        "messages_in_database": db.count_messages(),
        "messages_per_second_(last_10s)": round(len(recent_messages) / 10, 2),
        "frames_received": stats["frames_in"],
        "frames_sent": stats["frames_out"],
        "bytes_received": stats["bytes_in"],
        "bytes_sent": stats["bytes_out"],
        "uptime_seconds": int(now - stats["started_at"]),
    }
    for name, p in by_protocol.items():
        result[f"protocol_{name}"] = (
            f"{p['connections']} connections | in: {p['frames_in']} frames, avg "
            f"{_avg(p['bytes_in'], p['frames_in'])} B | out: {p['frames_out']} frames, avg "
            f"{_avg(p['bytes_out'], p['frames_out'])} B")
    return result


def stats_page():
    rows = "".join(f"<tr><td>{html.escape(str(k))}</td><td>{html.escape(str(v))}</td></tr>"
                   for k, v in get_stats().items())
    return ("<!DOCTYPE html><html><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width, initial-scale=1'>"
            "<title>Server stats</title></head><body style='font-family:sans-serif'>"
            "<h2>Server stats (live)</h2>"
            f"<table id='t' border='1' cellpadding='6' style='border-collapse:collapse'>{rows}</table>"
            "<script>"
            "async function refresh(){try{"
            "const r=await fetch('/stats.json',{cache:'no-store'});"
            "const d=await r.json();"
            "const t=document.getElementById('t');t.textContent='';"
            "for(const [k,v] of Object.entries(d)){"
            "const tr=t.insertRow();tr.insertCell().textContent=k;tr.insertCell().textContent=v;}"
            "}catch(e){}}"
            "setInterval(refresh,1000);"
            "</script></body></html>")


# ---------------------------------------------------------------------------
# Plain HTTP requests (not WebSocket): web page files and statistics
# ---------------------------------------------------------------------------
STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "application/javascript; charset=utf-8"),
    "/protocol.js": ("protocol.js", "application/javascript; charset=utf-8"),
}


def make_response(connection, status, body, content_type):
    response = connection.respond(status, body)
    if "Content-Type" in response.headers:              # respond() already set one: replace it
        del response.headers["Content-Type"]
    response.headers["Content-Type"] = content_type
    response.headers["Cache-Control"] = "no-store"
    return response


async def process_request(connection, request):
    """Called for every new connection BEFORE the WebSocket handshake."""
    if request.headers.get("Upgrade", "").lower() == "websocket":
        return None                                     # a phone opening a WebSocket: carry on

    path = request.path.split("?")[0]
    if path == "/stats":
        return make_response(connection, HTTPStatus.OK, stats_page(), "text/html; charset=utf-8")
    if path == "/stats.json":
        return make_response(connection, HTTPStatus.OK, json.dumps(get_stats()), "application/json")
    if path in STATIC_FILES:
        filename, content_type = STATIC_FILES[path]
        try:
            body = (CLIENT_DIR / filename).read_text(encoding="utf-8")
        except OSError:
            return make_response(connection, HTTPStatus.NOT_FOUND,
                                 f"{filename} is missing from the client folder\n", "text/plain; charset=utf-8")
        return make_response(connection, HTTPStatus.OK, body, content_type)
    return make_response(connection, HTTPStatus.NOT_FOUND, "Not found\n", "text/plain; charset=utf-8")


# ---------------------------------------------------------------------------
# Start the server
# ---------------------------------------------------------------------------
def get_local_ip():
    """This laptop's IP on the current network (changes when you switch to a hotspot!)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))                # nothing is actually sent
        return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"
    finally:
        s.close()


async def main():
    global db
    db = Database(DB_PATH)
    async with serve(handler, HOST, PORT, process_request=process_request,
                     ping_interval=5, ping_timeout=5):
        ip = get_local_ip()
        print(f"Chat server running (database: {DB_PATH})")
        print(f"  Phones open:  http://{ip}:{PORT}")
        print(f"  Stats page:   http://{ip}:{PORT}/stats")
        print("  Press Ctrl+C to stop")
        await asyncio.Future()                          # run forever


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nServer stopped")
