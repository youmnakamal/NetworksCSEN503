"""
server/database.py   (owner: Person 2 - database and offline sync)

Everything the server needs to REMEMBER lives here, in one SQLite file (chat.db):
  * users            - usernames and (scrambled) passwords
  * sessions         - login tokens, so a phone can reconnect without the password
  * messages         - every chat message, saved BEFORE it is delivered
  * groups / group_members - which groups exist and who is in them

server.py never writes SQL. It calls the methods of the Database class below.

How the three important requirements are met
  * NO LOSS        : a message is saved (commit) before the server tells anybody about it.
  * NO DUPLICATION : every message has a unique (sender, id) pair. Saving the same pair a
                     second time returns the old message instead of creating a new one.
  * OFFLINE SYNC   : every saved message gets a growing number `mid` (1, 2, 3, ...).
                     A phone remembers the last `mid` it saw and asks for everything newer.
"""
import hashlib
import hmac
import re
import secrets
import sqlite3
import time

PBKDF2_ROUNDS = 200_000        # how much work it takes to scramble a password (tests lower it)
MAX_TEXT = 2000               # longest allowed message
USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{3,20}$")
GROUP_RE = re.compile(r"^[A-Za-z0-9_-]{1,30}$")
MESSAGE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


class DatabaseError(Exception):
    """A problem the USER caused (bad username, empty message...). The text is shown to them."""


class Database:
    def __init__(self, path="chat.db"):
        # path ":memory:" makes a temporary database that disappears when the program ends
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row          # lets us read columns by name
        self._create_tables()

    # ------------------------------------------------------------------
    # Tables
    # ------------------------------------------------------------------
    def _create_tables(self):
        self.conn.executescript("""
            CREATE TABLE IF NOT EXISTS users (
                username      TEXT PRIMARY KEY COLLATE NOCASE,   -- "Aya" and "aya" are the same
                salt          TEXT NOT NULL,
                password_hash TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sessions (
                token_hash TEXT PRIMARY KEY,
                username   TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS messages (
                mid       INTEGER PRIMARY KEY AUTOINCREMENT, -- 1, 2, 3 ... never reused
                msg_id    TEXT NOT NULL,                     -- random id made by the phone
                kind      TEXT NOT NULL,                     -- 'chat' or 'group_chat'
                sender    TEXT NOT NULL,
                recipient TEXT,                              -- for 'chat'
                grp       TEXT,                              -- for 'group_chat'
                text      TEXT NOT NULL,
                ts        INTEGER NOT NULL,                  -- time saved (seconds)
                UNIQUE (sender, msg_id)                      -- <- this line blocks duplicates
            );
            CREATE INDEX IF NOT EXISTS idx_messages_recipient ON messages (recipient, mid);
            CREATE INDEX IF NOT EXISTS idx_messages_group ON messages (grp, mid);
            CREATE TABLE IF NOT EXISTS groups (
                name TEXT PRIMARY KEY COLLATE NOCASE
            );
            CREATE TABLE IF NOT EXISTS group_members (
                grp      TEXT NOT NULL COLLATE NOCASE,
                username TEXT NOT NULL COLLATE NOCASE,
                PRIMARY KEY (grp, username)
            );
        """)
        self.conn.commit()

    # ------------------------------------------------------------------
    # Users: registration and login
    # ------------------------------------------------------------------
    @staticmethod
    def _scramble(password, salt):
        """One-way scrambling (PBKDF2). The real password is never stored."""
        return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"),
                                   bytes.fromhex(salt), PBKDF2_ROUNDS).hex()

    def create_user(self, username, password):
        """Register a new user and return the username. Raises DatabaseError if not allowed."""
        if not isinstance(username, str) or not USERNAME_RE.match(username.strip()):
            raise DatabaseError("Username must be 3-20 characters: letters, digits, _ . -")
        if not isinstance(password, str) or len(password) < 6:
            raise DatabaseError("Password must be at least 6 characters")
        username = username.strip()
        salt = secrets.token_hex(16)                 # random extra ingredient, different per user
        try:
            self.conn.execute("INSERT INTO users (username, salt, password_hash) VALUES (?, ?, ?)",
                              (username, salt, self._scramble(password, salt)))
            self.conn.commit()
        except sqlite3.IntegrityError:
            raise DatabaseError("That username is already taken")
        return username

    def check_password(self, username, password):
        """Return the username if the password is right, otherwise None."""
        if not isinstance(username, str) or not isinstance(password, str):
            return None
        row = self.conn.execute("SELECT * FROM users WHERE username = ?",
                                (username.strip(),)).fetchone()
        if row is None:
            return None
        if hmac.compare_digest(self._scramble(password, row["salt"]), row["password_hash"]):
            return row["username"]
        return None

    def find_user(self, name):
        """Return the exact stored spelling of a username, or None if nobody has it."""
        if not isinstance(name, str):
            return None
        row = self.conn.execute("SELECT username FROM users WHERE username = ?",
                                (name.strip(),)).fetchone()
        return row["username"] if row else None

    def all_usernames(self):
        rows = self.conn.execute("SELECT username FROM users ORDER BY username").fetchall()
        return [r["username"] for r in rows]

    # ------------------------------------------------------------------
    # Login tokens (so a phone that reconnects does not need the password again)
    # ------------------------------------------------------------------
    @staticmethod
    def _hash_token(token):
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    def new_token(self, username):
        token = secrets.token_hex(16)
        self.conn.execute("INSERT INTO sessions (token_hash, username) VALUES (?, ?)",
                          (self._hash_token(token), username))
        self.conn.commit()
        return token

    def check_token(self, username, token):
        """Return the username if this token belongs to it, otherwise None."""
        if not isinstance(username, str) or not isinstance(token, str):
            return None
        row = self.conn.execute("SELECT username FROM sessions WHERE token_hash = ?",
                                (self._hash_token(token),)).fetchone()
        if row and row["username"].lower() == username.strip().lower():
            return row["username"]
        return None

    # ------------------------------------------------------------------
    # Messages: saving
    # ------------------------------------------------------------------
    @staticmethod
    def _to_dict(row):
        """Turn a database row into the dictionary that server.py sends to phones."""
        message = {"type": row["kind"], "mid": row["mid"], "id": row["msg_id"],
                   "from": row["sender"], "text": row["text"], "ts": row["ts"]}
        if row["kind"] == "group_chat":
            message["group"] = row["grp"]
        else:
            message["to"] = row["recipient"]
        return message

    def save_message(self, kind, msg_id, sender, text, recipient=None, group=None):
        """
        Save one message. Returns (message_dict, duplicate).
        duplicate is True when this exact message (same sender and id) was saved before;
        in that case nothing new is stored and the OLD message is returned.
        """
        if not isinstance(msg_id, str) or not MESSAGE_ID_RE.match(msg_id):
            raise DatabaseError("Invalid message id")
        if not isinstance(text, str) or not text.strip():
            raise DatabaseError("Message is empty")
        if len(text) > MAX_TEXT:
            raise DatabaseError(f"Message is too long (maximum {MAX_TEXT} characters)")

        old = self.conn.execute("SELECT * FROM messages WHERE sender = ? AND msg_id = ?",
                                (sender, msg_id)).fetchone()
        if old is not None:                                    # a retry: do not store it again
            return self._to_dict(old), True

        cursor = self.conn.execute(
            "INSERT INTO messages (msg_id, kind, sender, recipient, grp, text, ts) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (msg_id, kind, sender, recipient, group, text, int(time.time())))
        self.conn.commit()                                     # saved to disk BEFORE delivery
        row = self.conn.execute("SELECT * FROM messages WHERE mid = ?",
                                (cursor.lastrowid,)).fetchone()
        return self._to_dict(row), False

    # ------------------------------------------------------------------
    # Messages: offline sync and history
    # ------------------------------------------------------------------
    def messages_since(self, username, after_mid, limit=500):
        """
        Everything `username` is allowed to see with mid > after_mid, oldest first:
        messages they sent, messages sent to them, and messages in their groups.
        This is what makes sync on reconnect AND history on a new device work.
        """
        rows = self.conn.execute("""
            SELECT * FROM messages
            WHERE mid > ?
              AND (sender = ? COLLATE NOCASE
                   OR recipient = ? COLLATE NOCASE
                   OR grp IN (SELECT grp FROM group_members WHERE username = ?))
            ORDER BY mid
            LIMIT ?""", (after_mid, username, username, username, limit)).fetchall()
        return [self._to_dict(r) for r in rows]

    def max_message_id(self):
        row = self.conn.execute("SELECT COALESCE(MAX(mid), 0) AS m FROM messages").fetchone()
        return row["m"]

    def count_messages(self):
        return self.conn.execute("SELECT COUNT(*) AS c FROM messages").fetchone()["c"]

    # ------------------------------------------------------------------
    # Groups
    # ------------------------------------------------------------------
    def find_group(self, name):
        if not isinstance(name, str):
            return None
        row = self.conn.execute("SELECT name FROM groups WHERE name = ?", (name.strip(),)).fetchone()
        return row["name"] if row else None

    def join_group(self, name, username):
        """Join a group (created if new). Returns (group_name, sorted_member_list)."""
        if not isinstance(name, str) or not GROUP_RE.match(name.strip()):
            raise DatabaseError("Group names use 1-30 letters, digits, _ or -")
        group = self.find_group(name)
        if group is None:
            group = name.strip()
            self.conn.execute("INSERT INTO groups (name) VALUES (?)", (group,))
        self.conn.execute("INSERT OR IGNORE INTO group_members (grp, username) VALUES (?, ?)",
                          (group, username))
        self.conn.commit()
        return group, self.group_members(group)

    def group_members(self, group):
        rows = self.conn.execute("SELECT username FROM group_members WHERE grp = ? ORDER BY username",
                                 (group,)).fetchall()
        return [r["username"] for r in rows]

    def is_member(self, group, username):
        row = self.conn.execute("SELECT 1 FROM group_members WHERE grp = ? AND username = ?",
                                (group, username)).fetchone()
        return row is not None

    def groups_of(self, username):
        """{group name: [members]} for every group this user belongs to."""
        rows = self.conn.execute("SELECT grp FROM group_members WHERE username = ? ORDER BY grp",
                                 (username,)).fetchall()
        return {r["grp"]: self.group_members(r["grp"]) for r in rows}

    def group_history(self, group, limit=200):
        """The newest `limit` messages of a group, oldest first."""
        rows = self.conn.execute(
            "SELECT * FROM (SELECT * FROM messages WHERE grp = ? ORDER BY mid DESC LIMIT ?) ORDER BY mid",
            (group, limit)).fetchall()
        return [self._to_dict(r) for r in rows]


if __name__ == "__main__":
    # Quick manual check:  python server/database.py
    db = Database(":memory:")
    db.create_user("aya", "secret123")
    print("Database works. Users:", db.all_usernames())