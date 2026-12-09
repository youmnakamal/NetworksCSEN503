# Message protocols

Two application-layer protocols carry the same chat messages. A phone chooses one with the
URL it connects to:

| URL | Protocol |
|---|---|
| `ws://<laptop-ip>:8765/json` | **JSON** - one JSON object per WebSocket frame |
| `ws://<laptop-ip>:8765/text` | **TEXT** - our own line format, fields separated by `\|` |

Both run inside WebSocket frames, which run over TCP, over Wi-Fi.
Inside the server every message is a Python dictionary; `server/protocols.py` converts it to and
from either format, so a TEXT phone and a JSON phone can chat with each other.

## Conversation flow

1. Phone opens the WebSocket (`/json` or `/text`).
2. Phone sends `register` or `login` (a returning phone sends its saved `token` and the id of the
   last message it saw, `since`).
3. Server answers `login_ok`, then **replays every message with id > since** (offline sync), then `synced`.
4. Server sends `user_list` (who exists, who is online, my groups) and again whenever it changes.
5. Phone sends `chat` / `group_chat`; server saves it, forwards it, answers `ack`.
6. If the connection drops the phone reconnects by itself and repeats step 2. Messages it could not
   send are sent again with the **same id**, so the server stores them once.

## Messages: phone -> server

| type | JSON fields | TEXT frame |
|---|---|---|
| `register` | `username`, `password` | `REG\|username\|password` |
| `login` | `username`, `password` *or* `token`, `since` | `LOGIN\|username\|password\|token\|since` |
| `chat` | `id`, `to`, `text` | `SEND\|id\|to\|text` |
| `group_join` | `group` | `GJOIN\|group` |
| `group_chat` | `id`, `group`, `text` | `GSEND\|id\|group\|text` |

`id` is a random id made by the phone for each message (needed for duplicate protection).

## Messages: server -> phone

| type | JSON fields | TEXT frame |
|---|---|---|
| `login_ok` | `username`, `token` | `OK\|username\|token` |
| `error` | `error`, `id` (which message was rejected, may be empty) | `ERR\|error\|id` |
| `user_list` | `users`, `online`, `groups` | `USERS\|u1,u2\|online1,online2\|team:a,b;club:c` |
| `chat` | `mid`, `id`, `from`, `to`, `ts`, `text` | `CHAT\|mid\|id\|from\|to\|ts\|text` |
| `group_chat` | `mid`, `id`, `from`, `group`, `ts`, `text` | `GCHAT\|mid\|id\|from\|group\|ts\|text` |
| `ack` | `id`, `mid`, `delivered`, `duplicate` | `ACK\|id\|mid\|delivered\|duplicate` |
| `group_joined` | `group`, `members` | `GJOINED\|group\|a,b` |
| `synced` | `count` | `SYNCED\|count` |

* `mid` = message number given by the server (1, 2, 3 ...). It only grows and is used for sync.
* `delivered` = how many recipients were online when the message arrived (private chat: 1 or 0).
* `duplicate` = `1` if the server had already stored this exact message.

## Examples

```
JSON  {"type":"chat","id":"a1b2c3d4e5f60718","to":"sara","text":"hello"}
TEXT  SEND|a1b2c3d4e5f60718|sara|hello

JSON  {"type":"chat","mid":12,"id":"a1b2c3d4e5f60718","from":"youmna","to":"sara","ts":1764150000.5,"text":"hello"}
TEXT  CHAT|12|a1b2c3d4e5f60718|youmna|sara|1764150000.5|hello
```

## TEXT protocol rules

* One message per frame, one line. First field = command word, then the fields in a fixed order.
* Separator is `|`. Inside a text field these are escaped: `\` -> `\\`, `|` -> `\p`, newline -> `\n`, return -> `\r`.
* A list is written `a,b,c`; groups are written `name:member,member;name:member`.
* A wrong command or wrong number of fields is answered with an `error` message; the connection stays open.

## Why two protocols?

| | JSON | TEXT |
|---|---|---|
| Readability | very readable, self-describing | compact, needs the table above |
| Size of a chat frame | larger (field names repeat in every message) | smaller (measure it: `scripts/benchmark.py` prints the bytes per frame) |
| Extending it | add a field anywhere | fields are positional: change the table on both sides |
| Typical use | web APIs | constrained or low-bandwidth links |

## Rules that guarantee "no loss" and "no duplicates"

* The server writes a message to the database **before** it sends the `ack`.
* The phone keeps a message in its **outbox** until the `ack` arrives, and re-sends it after reconnecting.
* `UNIQUE(sender, client_id)` in the database means a re-sent message is stored only once.
* The phone remembers the highest `mid` it has seen (`cursor`); on reconnect the server replays everything newer.
* The phone ignores a message it already has (same `from` + `id`).

## Known limitations (be ready to explain them)

* One connection per username: logging in on a second device closes the first one (close code 4000).
* A group's old messages are only replayed on the phone that joins; other devices of the same user get new messages only.
* If `chat.db` is deleted while testing, phones with old saved data may show old chats; clear the browser data or log in with a new username.
* Passwords travel unencrypted on the local network (no TLS); encryption was not one of our extra features.
