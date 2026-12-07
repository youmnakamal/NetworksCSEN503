"""
tests/test_protocols.py   (owner: Person 4)

Automatic tests for server/protocols.py (the JSON and TEXT protocols).
Run from the project folder:   python -m unittest tests.test_protocols -v
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "server"))

from protocols import CODECS, ProtocolError, codec_for_path, CLIENT_TO_SERVER, SERVER_TO_CLIENT

TRICKY = "pipes | and \\p backslash \\ and\nnew lines\r\nأهلاً 👋 done"

CLIENT_MESSAGES = [
    {"type": "register", "username": "ali", "password": "pass|word"},
    {"type": "login", "username": "ali", "password": "", "token": "tok", "since": 42},
    {"type": "chat", "id": "abc12345", "to": "sara", "text": TRICKY},
    {"type": "group_join", "group": "team"},
    {"type": "group_chat", "id": "abc12346", "group": "team", "text": TRICKY},
]

SERVER_MESSAGES = [
    {"type": "login_ok", "username": "ali", "token": "tok_en-1"},
    {"type": "error", "error": "Wrong | username", "id": "abc12345"},
    {"type": "error", "error": "Plain error", "id": ""},
    {"type": "user_list", "users": ["ali", "sara"], "online": ["ali"],
     "groups": {"team": ["ali", "sara"], "solo": ["ali"]}},
    {"type": "user_list", "users": [], "online": [], "groups": {}},
    {"type": "chat", "mid": 7, "id": "abc12345", "from": "ali", "to": "sara", "ts": 1700000000.123456, "text": TRICKY},
    {"type": "group_chat", "mid": 8, "id": "abc12346", "from": "ali", "group": "team", "ts": 1700000001.5, "text": "hi"},
    {"type": "ack", "id": "abc12345", "mid": 7, "delivered": 2, "duplicate": True},
    {"type": "group_joined", "group": "team", "members": ["ali", "sara"]},
    {"type": "synced", "count": 3},
]


class RoundTripTests(unittest.TestCase):
    def test_every_client_message_survives_both_protocols(self):
        for name, codec in CODECS.items():
            for msg in CLIENT_MESSAGES:
                with self.subTest(protocol=name, type=msg["type"]):
                    decoded = codec.decode_client(codec.encode_client(msg))
                    for key, value in msg.items():
                        self.assertEqual(decoded[key], value)

    def test_every_server_message_survives_both_protocols(self):
        for name, codec in CODECS.items():
            for msg in SERVER_MESSAGES:
                with self.subTest(protocol=name, type=msg["type"]):
                    self.assertEqual(codec.decode_server(codec.encode_server(msg)), msg)

    def test_all_message_types_are_covered_by_the_tests(self):
        self.assertEqual({m["type"] for m in CLIENT_MESSAGES}, set(CLIENT_TO_SERVER))
        self.assertEqual({m["type"] for m in SERVER_MESSAGES}, set(SERVER_TO_CLIENT))


class TextProtocolTests(unittest.TestCase):
    text = CODECS["text"]

    def test_frame_looks_like_documented(self):
        frame = self.text.encode_client({"type": "chat", "id": "a1b2c3d4", "to": "sara", "text": "hi"})
        self.assertEqual(frame, "SEND|a1b2c3d4|sara|hi")

    def test_a_frame_is_always_one_line(self):
        frame = self.text.encode_client({"type": "chat", "id": "a1b2c3d4", "to": "sara", "text": "a\nb\r\nc"})
        self.assertNotIn("\n", frame)
        self.assertNotIn("\r", frame)

    def test_pipe_inside_text_does_not_break_the_field_count(self):
        frame = self.text.encode_client({"type": "chat", "id": "a1b2c3d4", "to": "sara", "text": "a|b|c"})
        self.assertEqual(frame.count("|"), 3)
        self.assertEqual(self.text.decode_client(frame)["text"], "a|b|c")

    def test_bad_frames_raise_protocol_error(self):
        bad_frames = ["", "HELLO|x", "SEND|only|two", "SEND|a|b|c|too|many", "LOGIN|a|b|c|notanumber",
                      "chat|a1b2c3d4|sara|hi", b"\xff\xfe"]
        for frame in bad_frames:
            with self.subTest(frame=frame):
                with self.assertRaises(ProtocolError):
                    self.text.decode_client(frame)

    def test_unknown_message_type_cannot_be_encoded(self):
        with self.assertRaises(ProtocolError):
            self.text.encode_server({"type": "nonsense"})

    def test_missing_fields_use_defaults(self):
        frame = self.text.encode_server({"type": "chat", "mid": 1, "id": "abc", "from": "a", "to": "b", "text": "x"})
        self.assertEqual(self.text.decode_server(frame)["ts"], 0.0)


class JsonProtocolTests(unittest.TestCase):
    json_codec = CODECS["json"]

    def test_bad_json_raises_protocol_error(self):
        for raw in ["", "not json", "[1,2,3]", "123", '{"no_type": 1}', '{"type": 5}', None]:
            with self.subTest(raw=raw):
                with self.assertRaises(ProtocolError):
                    self.json_codec.decode_client(raw)

    def test_non_ascii_text_stays_readable(self):
        frame = self.json_codec.encode_server({"type": "synced", "count": 1, "note": "أهلاً"})
        self.assertIn("أهلاً", frame)


class RegistryTests(unittest.TestCase):
    def test_codec_for_path(self):
        self.assertEqual(codec_for_path("/json").name, "json")
        self.assertEqual(codec_for_path("/text").name, "text")
        self.assertEqual(codec_for_path("/TEXT").name, "text")
        self.assertEqual(codec_for_path("/").name, "json")           # default
        self.assertEqual(codec_for_path("/json?x=1").name, "json")
        self.assertIsNone(codec_for_path("/xml"))

    def test_text_frames_are_smaller_than_json_for_a_chat_message(self):
        msg = {"type": "chat", "mid": 12345, "id": "a1b2c3d4e5f60718", "from": "youmna",
               "to": "sara", "ts": 1700000000.123, "text": "hello"}
        json_size = len(CODECS["json"].encode_server(msg).encode("utf-8"))
        text_size = len(CODECS["text"].encode_server(msg).encode("utf-8"))
        self.assertLess(text_size, json_size)


if __name__ == "__main__":
    unittest.main()
