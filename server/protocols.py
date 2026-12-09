"""
server/protocols.py   (owner: Person 4)

The two APPLICATION-LAYER PROTOCOLS of our chat system.
A protocol = the rules, format and syntax used to exchange messages.

  1. JSON  - every message is one JSON object, for example
             {"type":"chat","id":"a1b2c3d4","to":"sara","text":"hi"}

  2. TEXT  - a custom protocol we designed ourselves: one line per message,
             a command word followed by fields separated by "|", for example
             SEND|a1b2c3d4|sara|hi

Both protocols travel inside WebSocket frames, which travel over TCP.
A phone chooses its protocol with the URL it connects to:

        ws://LAPTOP-IP:8765/json        or        ws://LAPTOP-IP:8765/text

Inside the server every message is a plain Python dictionary. A "codec"
translates between that dictionary and the text that is sent on the network.
So the rest of the server does not care which protocol a phone uses, and a
phone speaking TEXT can chat with a phone speaking JSON.

Direction names used below:
  "client -> server"  messages a phone sends (register, login, chat, ...)
  "server -> client"  messages the server sends (login_ok, chat, ack, ...)
"""
import json

DEFAULT_PROTOCOL = "json"


class ProtocolError(Exception):
    """A frame could not be understood (bad syntax, unknown command, wrong number of fields)."""


# =============================================================================
# Protocol 1: JSON
# =============================================================================
class JsonCodec:
    name = "json"

    @staticmethod
    def _dump(msg):
        # No spaces after separators keeps frames small.
        # ensure_ascii=False keeps Arabic/emoji readable instead of \uXXXX escapes.
        return json.dumps(msg, separators=(",", ":"), ensure_ascii=False)

    @staticmethod
    def _load(raw):
        try:
            msg = json.loads(raw)
        except (ValueError, TypeError):
            raise ProtocolError("Invalid JSON")
        if not isinstance(msg, dict) or not isinstance(msg.get("type"), str):
            raise ProtocolError("A message must be a JSON object with a text field 'type'")
        return msg

    # The server uses encode_server / decode_client.
    # Test bots and the benchmark use encode_client / decode_server.
    def encode_server(self, msg):
        return self._dump(msg)

    def encode_client(self, msg):
        return self._dump(msg)

    def decode_client(self, raw):
        return self._load(raw)

    def decode_server(self, raw):
        return self._load(raw)


# =============================================================================
# Protocol 2: TEXT  (custom, line based, "|" separated)
# =============================================================================
# Each entry:  message type -> (COMMAND, [(field name, field kind), ...])
#
# Field kinds:
#   str     text (special characters are escaped, see below)
#   int     whole number            float   decimal number
#   bool    sent as 1 or 0
#   list    values joined with ","          e.g.  alice,bob,carol
#   groups  groups with members, written as   team:alice,bob;friends:sara
#
# Escaping inside text fields (so a message may contain "|" or new lines):
#   \   ->  \\          |   ->  \p          newline  ->  \n          return  ->  \r

CLIENT_TO_SERVER = {
    "register":   ("REG",    [("username", "str"), ("password", "str")]),
    "login":      ("LOGIN",  [("username", "str"), ("password", "str"), ("token", "str"), ("since", "int")]),
    "chat":       ("SEND",   [("id", "str"), ("to", "str"), ("text", "str")]),
    "group_join": ("GJOIN",  [("group", "str")]),
    "group_chat": ("GSEND",  [("id", "str"), ("group", "str"), ("text", "str")]),
}

SERVER_TO_CLIENT = {
    "login_ok":     ("OK",      [("username", "str"), ("token", "str")]),
    "error":        ("ERR",     [("error", "str"), ("id", "str")]),
    "user_list":    ("USERS",   [("users", "list"), ("online", "list"), ("groups", "groups")]),
    "chat":         ("CHAT",    [("mid", "int"), ("id", "str"), ("from", "str"), ("to", "str"), ("ts", "float"), ("text", "str")]),
    "group_chat":   ("GCHAT",   [("mid", "int"), ("id", "str"), ("from", "str"), ("group", "str"), ("ts", "float"), ("text", "str")]),
    "ack":          ("ACK",     [("id", "str"), ("mid", "int"), ("delivered", "int"), ("duplicate", "bool")]),
    "group_joined": ("GJOINED", [("group", "str"), ("members", "list")]),
    "synced":       ("SYNCED",  [("count", "int")]),
}

# Reverse tables (COMMAND -> (type, fields)) used when decoding.
_REVERSE = {
    "c2s": {code: (type_name, fields) for type_name, (code, fields) in CLIENT_TO_SERVER.items()},
    "s2c": {code: (type_name, fields) for type_name, (code, fields) in SERVER_TO_CLIENT.items()},
}

_DEFAULTS = {"str": "", "int": 0, "float": 0.0, "bool": False, "list": [], "groups": {}}


def _escape(text):
    return (text.replace("\\", "\\\\").replace("|", "\\p")
                .replace("\n", "\\n").replace("\r", "\\r"))


def _unescape(text):
    out = []
    i = 0
    while i < len(text):
        ch = text[i]
        if ch == "\\" and i + 1 < len(text):
            nxt = text[i + 1]
            out.append({"\\": "\\", "p": "|", "n": "\n", "r": "\r"}.get(nxt, nxt))
            i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _value_to_text(value, kind):
    if value is None:
        value = _DEFAULTS[kind]
    if kind == "str":
        return _escape(str(value))
    if kind == "int":
        return str(int(value))
    if kind == "float":
        return repr(float(value))
    if kind == "bool":
        return "1" if value else "0"
    if kind == "list":
        return _escape(",".join(str(v) for v in value))
    if kind == "groups":
        return _escape(";".join(f"{name}:{','.join(members)}" for name, members in value.items()))
    raise ProtocolError(f"Unknown field kind {kind}")


def _text_to_value(text, kind):
    try:
        if kind == "str":
            return _unescape(text)
        if kind == "int":
            return int(text) if text else 0
        if kind == "float":
            return float(text) if text else 0.0
        if kind == "bool":
            return text == "1"
        if kind == "list":
            plain = _unescape(text)
            return plain.split(",") if plain else []
        if kind == "groups":
            plain = _unescape(text)
            groups = {}
            for part in plain.split(";"):
                if part:
                    name, _, members = part.partition(":")
                    groups[name] = members.split(",") if members else []
            return groups
    except ValueError:
        raise ProtocolError(f"Bad {kind} value: {text!r}")
    raise ProtocolError(f"Unknown field kind {kind}")


class TextCodec:
    name = "text"

    @staticmethod
    def _encode(msg, table):
        type_name = msg.get("type")
        if type_name not in table:
            raise ProtocolError(f"The TEXT protocol has no message type {type_name!r}")
        code, fields = table[type_name]
        return "|".join([code] + [_value_to_text(msg.get(name), kind) for name, kind in fields])

    @staticmethod
    def _decode(raw, reverse_table):
        if isinstance(raw, bytes):
            try:
                raw = raw.decode("utf-8")
            except UnicodeDecodeError:
                raise ProtocolError("Frame is not valid UTF-8")
        if not isinstance(raw, str):
            raise ProtocolError("Frame must be text")
        parts = raw.split("|")
        code = parts[0]
        if code not in reverse_table:
            raise ProtocolError(f"Unknown command {code[:20]!r}")
        type_name, fields = reverse_table[code]
        if len(parts) - 1 != len(fields):
            raise ProtocolError(f"{code} needs {len(fields)} fields but got {len(parts) - 1}")
        msg = {"type": type_name}
        for (name, kind), text in zip(fields, parts[1:]):
            msg[name] = _text_to_value(text, kind)
        return msg

    def encode_server(self, msg):
        return self._encode(msg, SERVER_TO_CLIENT)

    def encode_client(self, msg):
        return self._encode(msg, CLIENT_TO_SERVER)

    def decode_client(self, raw):
        return self._decode(raw, _REVERSE["c2s"])

    def decode_server(self, raw):
        return self._decode(raw, _REVERSE["s2c"])


# =============================================================================
# Registry: pick a codec from the URL path the phone connected to
# =============================================================================
CODECS = {"json": JsonCodec(), "text": TextCodec()}


def codec_for_path(path):
    """'/json' -> JsonCodec, '/text' -> TextCodec, '/' -> default, anything else -> None."""
    name = (path or "/").split("?")[0].strip("/").lower() or DEFAULT_PROTOCOL
    return CODECS.get(name)
