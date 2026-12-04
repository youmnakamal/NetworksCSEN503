"""
tests/test_server_logic.py   (owner: Person 1)

Tests the REAL server code (server/server.py) with FAKE phones.
A fake phone is a small Python object that behaves like a WebSocket connection,
so these tests need no network, no Wi-Fi and no real phones.

Run from the project folder:   python -m unittest tests.test_server_logic -v

What is checked: login, live chat, offline sync, no duplicates, groups, a phone
disconnecting, the two protocols talking to each other, and garbage input.
"""
import asyncio
import sys
import types
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "server"))

try:                                    # use the real library when it is installed
    import websockets  # noqa: F401
except ImportError:                     # otherwise a tiny stand-in, just enough to import server.py
    exc_mod = types.ModuleType("websockets.exceptions")

    class ConnectionClosed(Exception):
        def __init__(self, *args):
            super().__init__("connection closed")

    exc_mod.ConnectionClosed = ConnectionClosed
    srv_mod = types.ModuleType("websockets.asyncio.server")
    srv_mod.serve = None
    asyncio_mod = types.ModuleType("websockets.asyncio")
    root_mod = types.ModuleType("websockets")
    sys.modules.update({"websockets": root_mod, "websockets.asyncio": asyncio_mod,
                        "websockets.asyncio.server": srv_mod, "websockets.exceptions": exc_mod})

import server                                    # noqa: E402  (the real server code)
from database import Database                    # noqa: E402
import database                                   # noqa: E402
from protocols import CODECS                      # noqa: E402

database.PBKDF2_ROUNDS = 1000


class FakePhone:
    """Looks like a WebSocket connection to the server; lets the test play a phone."""

    def __init__(self, protocol="json"):
        self.request = types.SimpleNamespace(path="/" + protocol)
        self.remote_address = ("fake-phone", 0)
        self.codec = CODECS[protocol]
        self.incoming = asyncio.Queue()
        self.sent = []                           # frames the server sent to this phone
        self.closed = False
        self.close_code = None
        self.task = None

    # ---- what the server calls ----
    async def send(self, text):
        if self.closed:
            raise server.ConnectionClosed(None, None)
        self.sent.append(text)

    async def close(self, code=1000, reason=""):
        self.closed = True
        self.close_code = code
        self.incoming.put_nowait(None)

    def __aiter__(self):
        return self

    async def __anext__(self):
        item = await self.incoming.get()
        if item is None:
            raise StopAsyncIteration
        return item

    # ---- what the test calls ----
    def connect(self):
        self.task = asyncio.ensure_future(server.handler(self))

    async def say(self, msg):
        self.incoming.put_nowait(self.codec.encode_client(msg))
        await settle()

    async def say_raw(self, raw):
        self.incoming.put_nowait(raw)
        await settle()

    async def hang_up(self):
        self.closed = True
        self.incoming.put_nowait(None)
        await settle()

    def received(self, type_name=None):
        msgs = [self.codec.decode_server(f) for f in self.sent]
        return [m for m in msgs if type_name is None or m["type"] == type_name]


async def settle():
    for _ in range(10):
        await asyncio.sleep(0)
    await asyncio.sleep(0.01)


async def new_phone(protocol="json"):
    phone = FakePhone(protocol)
    phone.connect()
    await settle()
    return phone


async def register(name, protocol="json", password="secret123"):
    phone = await new_phone(protocol)
    await phone.say({"type": "register", "username": name, "password": password})
    return phone


def run(coro):
    return asyncio.run(coro)


class ServerTestCase(unittest.TestCase):
    def setUp(self):
        server.db = Database(":memory:")
        server.clients.clear()
        for key in server.stats:
            if key != "started_at":
                server.stats[key] = 0
        for counters in server.by_protocol.values():
            for key in counters:
                counters[key] = 0
        server.recent_messages.clear()


class LoginTests(ServerTestCase):
    def test_register_login_and_wrong_password(self):
        async def scenario():
            alice = await register("alice")
            self.assertEqual(alice.received("login_ok")[0]["username"], "alice")
            self.assertIn("alice", server.clients)

            await alice.hang_up()
            self.assertNotIn("alice", server.clients)

            wrong = await new_phone()
            await wrong.say({"type": "login", "username": "alice", "password": "nope-nope"})
            self.assertEqual(wrong.received("error")[0]["error"], "Wrong username or password")

            right = await new_phone()
            await right.say({"type": "login", "username": "alice", "password": "secret123", "since": 0})
            self.assertEqual(len(right.received("login_ok")), 1)
        run(scenario())

    def test_duplicate_username_is_rejected(self):
        async def scenario():
            await register("alice")
            second = await register("alice")
            self.assertEqual(second.received("error")[0]["error"], "That username is already taken")
        run(scenario())

    def test_messages_before_login_are_refused(self):
        async def scenario():
            phone = await new_phone()
            await phone.say({"type": "chat", "id": "abcdef12", "to": "bob", "text": "hi"})
            self.assertEqual(phone.received("error")[0]["error"], "Please log in first")
        run(scenario())

    def test_token_resume_and_forged_token(self):
        async def scenario():
            alice = await register("alice")
            token = alice.received("login_ok")[0]["token"]
            await alice.hang_up()

            resumed = await new_phone()
            await resumed.say({"type": "login", "username": "alice", "token": token, "since": 0})
            self.assertEqual(len(resumed.received("login_ok")), 1)

            forged = await new_phone()
            await forged.say({"type": "login", "username": "alice", "token": "forged", "since": 0})
            self.assertEqual(forged.received("error")[0]["error"], "Session expired, please log in again")
        run(scenario())

    def test_second_login_replaces_the_first_connection(self):
        async def scenario():
            first = await register("alice")
            second = await new_phone()
            await second.say({"type": "login", "username": "alice", "password": "secret123", "since": 0})
            self.assertTrue(first.closed)
            self.assertEqual(first.close_code, 4000)
            self.assertIs(server.clients["alice"].websocket, second)
        run(scenario())


class ChatTests(ServerTestCase):
    def test_live_two_way_chat(self):
        async def scenario():
            alice = await register("alice")
            bob = await register("bob")
            await alice.say({"type": "chat", "id": "alice-001", "to": "bob", "text": "hi bob"})
            self.assertEqual([m["text"] for m in bob.received("chat")], ["hi bob"])
            ack = alice.received("ack")[-1]
            self.assertEqual((ack["id"], ack["delivered"], ack["duplicate"]), ("alice-001", 1, False))

            await bob.say({"type": "chat", "id": "bob-0001", "to": "alice", "text": "hi alice"})
            self.assertEqual([m["text"] for m in alice.received("chat")], ["hi alice"])
        run(scenario())

    def test_offline_message_is_replayed_on_reconnect(self):
        async def scenario():
            alice = await register("alice")
            bob = await register("bob")
            await bob.hang_up()

            await alice.say({"type": "chat", "id": "alice-001", "to": "bob", "text": "while you were away"})
            self.assertEqual(alice.received("ack")[-1]["delivered"], 0)    # bob was offline

            bob2 = await new_phone()
            await bob2.say({"type": "login", "username": "bob", "password": "secret123", "since": 0})
            self.assertEqual([m["text"] for m in bob2.received("chat")], ["while you were away"])
            self.assertEqual(bob2.received("synced")[0]["count"], 1)
        run(scenario())

    def test_reconnect_only_replays_what_was_missed(self):
        async def scenario():
            alice = await register("alice")
            bob = await register("bob")
            await alice.say({"type": "chat", "id": "alice-001", "to": "bob", "text": "first"})
            seen = bob.received("chat")[-1]["mid"]
            await bob.hang_up()
            await alice.say({"type": "chat", "id": "alice-002", "to": "bob", "text": "second"})

            bob2 = await new_phone()
            await bob2.say({"type": "login", "username": "bob", "password": "secret123", "since": seen})
            self.assertEqual([m["text"] for m in bob2.received("chat")], ["second"])
        run(scenario())

    def test_resending_the_same_message_creates_no_duplicate(self):
        async def scenario():
            alice = await register("alice")
            bob = await register("bob")
            frame = {"type": "chat", "id": "alice-001", "to": "bob", "text": "only once"}
            await alice.say(frame)
            await alice.say(frame)                                            # the retry
            self.assertEqual(len(bob.received("chat")), 1)
            self.assertEqual(server.db.count_messages(), 1)
            acks = alice.received("ack")
            self.assertEqual([a["duplicate"] for a in acks], [False, True])
            self.assertEqual(acks[0]["mid"], acks[1]["mid"])
        run(scenario())

    def test_unknown_recipient_and_self_message_are_errors_with_the_message_id(self):
        async def scenario():
            alice = await register("alice")
            await alice.say({"type": "chat", "id": "alice-001", "to": "ghost", "text": "hi"})
            await alice.say({"type": "chat", "id": "alice-002", "to": "alice", "text": "hi me"})
            errors = alice.received("error")
            self.assertEqual([e["id"] for e in errors], ["alice-001", "alice-002"])
            self.assertEqual(server.db.count_messages(), 0)
        run(scenario())


class GroupTests(ServerTestCase):
    def test_group_chat_reaches_members_only(self):
        async def scenario():
            alice = await register("alice")
            bob = await register("bob")
            carol = await register("carol")
            for phone in (alice, bob):
                await phone.say({"type": "group_join", "group": "team"})
            await alice.say({"type": "group_chat", "id": "alice-001", "group": "team", "text": "hello team"})
            self.assertEqual([m["text"] for m in bob.received("group_chat")], ["hello team"])
            self.assertEqual(carol.received("group_chat"), [])
            self.assertEqual(alice.received("ack")[-1]["delivered"], 1)
        run(scenario())

    def test_non_member_cannot_post(self):
        async def scenario():
            alice = await register("alice")
            bob = await register("bob")
            await alice.say({"type": "group_join", "group": "team"})
            await bob.say({"type": "group_chat", "id": "bob-0001", "group": "team", "text": "let me in"})
            self.assertEqual(bob.received("error")[-1]["error"], "Join the group first")
        run(scenario())

    def test_new_member_receives_group_history(self):
        async def scenario():
            alice = await register("alice")
            bob = await register("bob")
            await alice.say({"type": "group_join", "group": "team"})
            await alice.say({"type": "group_chat", "id": "alice-001", "group": "team", "text": "old news"})
            await bob.say({"type": "group_join", "group": "team"})
            self.assertEqual([m["text"] for m in bob.received("group_chat")], ["old news"])
            self.assertEqual(bob.received("group_joined")[0]["members"], ["alice", "bob"])
        run(scenario())


class RobustnessTests(ServerTestCase):
    def test_one_phone_disconnecting_does_not_disturb_the_others(self):
        async def scenario():
            alice = await register("alice")
            bob = await register("bob")
            carol = await register("carol")
            await bob.hang_up()                                               # bob loses Wi-Fi
            self.assertNotIn("bob", server.clients)
            await alice.say({"type": "chat", "id": "alice-001", "to": "carol", "text": "still working"})
            self.assertEqual([m["text"] for m in carol.received("chat")], ["still working"])
            self.assertEqual(alice.received("user_list")[-1]["online"], ["alice", "carol"])
        run(scenario())

    def test_a_dead_connection_does_not_crash_the_sender(self):
        async def scenario():
            alice = await register("alice")
            bob = await register("bob")
            bob.closed = True                       # bob's socket died, the server has not noticed yet
            await alice.say({"type": "chat", "id": "alice-001", "to": "bob", "text": "are you there?"})
            self.assertEqual(len(alice.received("ack")), 1)            # alice still gets her answer
            self.assertEqual(server.db.count_messages(), 1)            # and the message is saved for bob
        run(scenario())

    def test_garbage_input_gets_an_error_and_the_connection_survives(self):
        async def scenario():
            alice = await register("alice")
            await alice.say_raw("this is not json")
            await alice.say_raw('{"type": "launch_missiles"}')
            await alice.say_raw("[1, 2, 3]")
            self.assertEqual(len(alice.received("error")), 3)
            await alice.say({"type": "group_join", "group": "team"})
            self.assertEqual(len(alice.received("group_joined")), 1)    # still alive
        run(scenario())

    def test_unknown_protocol_path_is_refused(self):
        async def scenario():
            phone = FakePhone("json")
            phone.request = types.SimpleNamespace(path="/xml")
            phone.connect()
            await settle()
            self.assertTrue(phone.closed)
            self.assertEqual(phone.close_code, 1008)
        run(scenario())

    def test_resending_after_the_database_rejected_a_message(self):
        async def scenario():
            alice = await register("alice")
            await register("bob")
            await alice.say({"type": "chat", "id": "bad", "to": "bob", "text": "id too short"})
            self.assertEqual(alice.received("error")[-1]["id"], "bad")
        run(scenario())


class ProtocolInteroperabilityTests(ServerTestCase):
    def test_text_phone_and_json_phone_can_chat(self):
        async def scenario():
            alice = await register("alice", protocol="text")
            bob = await register("bob", protocol="json")
            await alice.say({"type": "chat", "id": "alice-001", "to": "bob", "text": "from TEXT | to JSON"})
            self.assertEqual(bob.received("chat")[0]["text"], "from TEXT | to JSON")
            await bob.say({"type": "chat", "id": "bob-0001", "to": "alice", "text": "from JSON to TEXT"})
            self.assertEqual(alice.received("chat")[0]["text"], "from JSON to TEXT")
            self.assertTrue(alice.sent[0].startswith("OK|"))              # TEXT frames really are TEXT
            self.assertTrue(bob.sent[0].startswith("{"))
        run(scenario())


class StatsTests(ServerTestCase):
    def test_statistics_are_counted(self):
        async def scenario():
            alice = await register("alice", protocol="text")
            bob = await register("bob", protocol="json")
            await alice.say({"type": "chat", "id": "alice-001", "to": "bob", "text": "hi"})
            s = server.get_stats()
            self.assertEqual(s["active_connections"], 2)
            self.assertEqual(s["messages_since_start"], 1)
            self.assertEqual(s["messages_in_database"], 1)
            self.assertEqual(s["logged_in_users"], "alice, bob")
            self.assertGreater(s["messages_per_second_(last_10s)"], 0)
            self.assertIn("1 connections", s["protocol_text"])
            self.assertIn("1 connections", s["protocol_json"])
            await bob.hang_up()
            self.assertEqual(server.get_stats()["active_connections"], 1)
        run(scenario())

    def test_stats_page_is_safe_html(self):
        async def scenario():
            await register("alice")
            page = server.stats_page()
            self.assertIn("<table", page)
            self.assertIn("alice", page)
        run(scenario())


class FakeHeaders:
    """Behaves like websockets' Headers: setting a name that exists ADDS a second value."""

    def __init__(self):
        self.items = []

    def __setitem__(self, key, value):
        self.items.append((key, value))

    def __delitem__(self, key):
        self.items = [(k, v) for k, v in self.items if k.lower() != key.lower()]

    def __contains__(self, key):
        return any(k.lower() == key.lower() for k, _ in self.items)

    def get(self, key, default=None):
        for k, v in self.items:
            if k.lower() == key.lower():
                return v
        return default

    def all(self, key):
        return [v for k, v in self.items if k.lower() == key.lower()]


class FakeResponse:
    def __init__(self, status, body):
        self.status_code, self.body, self.headers = status, body, FakeHeaders()


class FakeConnection:
    def respond(self, status, text):
        response = FakeResponse(status, text)
        response.headers["Content-Type"] = "text/plain; charset=utf-8"    # respond() always sets this
        return response


def fake_request(path, upgrade=None):
    headers = FakeHeaders()
    if upgrade:
        headers["Upgrade"] = upgrade
    return types.SimpleNamespace(path=path, headers=headers)


class HttpTests(ServerTestCase):
    def call(self, path, upgrade=None):
        return run(server.process_request(FakeConnection(), fake_request(path, upgrade)))

    def test_websocket_handshakes_are_not_intercepted(self):
        self.assertIsNone(self.call("/json", upgrade="websocket"))
        self.assertIsNone(self.call("/", upgrade="WebSocket"))

    def test_stats_page_has_exactly_one_content_type(self):
        response = self.call("/stats")
        self.assertEqual(response.headers.all("Content-Type"), ["text/html; charset=utf-8"])
        self.assertIn("Server stats", response.body)

    def test_stats_json_is_valid_json(self):
        import json
        response = self.call("/stats.json")
        self.assertEqual(response.headers.all("Content-Type"), ["application/json"])
        self.assertIn("active_connections", json.loads(response.body))

    def test_web_page_files_are_served_from_the_client_folder(self):
        for path, content_type in [("/", "text/html"), ("/index.html", "text/html"),
                                   ("/style.css", "text/css"), ("/app.js", "application/javascript"),
                                   ("/protocol.js", "application/javascript")]:
            with self.subTest(path=path):
                response = self.call(path)
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.headers.all("Content-Type")[0].startswith(content_type))
                self.assertGreater(len(response.body), 100)

    def test_unknown_page_is_404(self):
        self.assertEqual(self.call("/secret.db").status_code, 404)
        self.assertEqual(self.call("/../server/database.py").status_code, 404)



if __name__ == "__main__":
    unittest.main()
