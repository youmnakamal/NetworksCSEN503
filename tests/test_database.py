"""
tests/test_database.py   (owner: Person 2)
Tests database.py on its own, with no server and no phones.
Run from the project folder:   python -m unittest tests.test_database -v
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "server"))

import database                                   # noqa: E402
from database import Database, DatabaseError      # noqa: E402

database.PBKDF2_ROUNDS = 1000                     # faster password scrambling for tests


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        self.db = Database(":memory:")            # a fresh, empty database for every test
        self.db.create_user("alice", "secret123")
        self.db.create_user("bob", "secret123")

    def test_duplicate_username_is_rejected(self):
        with self.assertRaises(DatabaseError):
            self.db.create_user("alice", "another1")

    def test_login_with_right_and_wrong_password(self):
        self.assertEqual(self.db.check_password("alice", "secret123"), "alice")
        self.assertIsNone(self.db.check_password("alice", "wrong-pass"))

    def test_token_works_and_forged_token_does_not(self):
        token = self.db.new_token("alice")
        self.assertEqual(self.db.check_token("alice", token), "alice")
        self.assertIsNone(self.db.check_token("alice", "forged"))

    def test_same_message_is_stored_only_once(self):
        first, dup1 = self.db.save_message("chat", "alice-001", "alice", "hi", recipient="bob")
        again, dup2 = self.db.save_message("chat", "alice-001", "alice", "hi", recipient="bob")
        self.assertFalse(dup1)
        self.assertTrue(dup2)
        self.assertEqual(first["mid"], again["mid"])
        self.assertEqual(self.db.count_messages(), 1)

    def test_bad_message_is_rejected(self):
        with self.assertRaises(DatabaseError):
            self.db.save_message("chat", "bad", "alice", "id too short", recipient="bob")
        with self.assertRaises(DatabaseError):
            self.db.save_message("chat", "alice-002", "alice", "   ", recipient="bob")

    def test_offline_sync_returns_only_what_was_missed(self):
        self.db.save_message("chat", "alice-001", "alice", "first", recipient="bob")
        self.db.save_message("chat", "alice-002", "alice", "second", recipient="bob")
        everything = [m["text"] for m in self.db.messages_since("bob", 0)]
        after_first = [m["text"] for m in self.db.messages_since("bob", 1)]
        self.assertEqual(everything, ["first", "second"])
        self.assertEqual(after_first, ["second"])

    def test_groups_history_and_membership(self):
        self.db.join_group("team", "alice")
        self.db.join_group("team", "bob")
        self.assertEqual(self.db.group_members("team"), ["alice", "bob"])
        self.db.save_message("group_chat", "alice-003", "alice", "hello team", group="team")
        self.assertEqual(self.db.group_history("team")[0]["text"], "hello team")
        self.assertTrue(self.db.is_member("team", "bob"))


if __name__ == "__main__":
    unittest.main()