import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from telegram_agent import api, cli, store


class FakeBot:
    def __init__(self):
        self.calls = []

    def call(self, method, params=None, files=None, timeout=None):
        self.calls.append((method, params, files))
        if method == "getFile":
            return {"file_path": "photos/x.jpg"}
        return {}

    def download(self, file_path, dest):
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"img")
        return dest


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"TELEGRAM_AGENT_HOME": self.tmp.name}, clear=False)
        self.env.start()
        for name in store.TOKEN_NAMES:
            os.environ.pop(name, None)

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()


class SplitText(unittest.TestCase):
    def test_short_text_is_one_chunk(self):
        self.assertEqual(api.split_text("  hi  "), ["hi"])

    def test_empty_text_has_no_chunks(self):
        self.assertEqual(api.split_text("   "), [])

    def test_long_text_splits_on_lines_and_keeps_everything(self):
        text = "\n".join(f"line {i} " + "x" * 50 for i in range(200))
        chunks = api.split_text(text, limit=500)
        self.assertTrue(all(len(c) <= 500 for c in chunks))
        self.assertEqual("\n".join(chunks).split(), text.split())

    def test_unbroken_text_is_cut_at_the_limit(self):
        chunks = api.split_text("y" * 1200, limit=500)
        self.assertEqual([len(c) for c in chunks], [500, 500, 200])


class Token(Base):
    def test_token_comes_from_the_env_file(self):
        env = Path(self.tmp.name) / ".env"
        env.write_text('OTHER=1\nTG_TOKEN="123:abc"\n')
        self.assertEqual(store.find_token({"env_file": str(env)}), "123:abc")

    def test_environment_wins(self):
        with mock.patch.dict(os.environ, {"TG_TOKEN": "9:z"}):
            self.assertEqual(store.find_token({}), "9:z")

    def test_missing_token_is_an_error(self):
        with self.assertRaises(SystemExit):
            store.find_token({})

    def test_bot_never_shows_its_token(self):
        bot = api.Bot("123:secret")
        self.assertNotIn("secret", repr(bot))

    def test_state_file_is_private(self):
        store.save({"enabled": True})
        self.assertEqual(store.state_path().stat().st_mode & 0o777, 0o600)
        self.assertEqual(store.load(), {"enabled": True})


class Events(Base):
    state = {"chat_id": 10, "user_id": 20,
             "polls": {"p1": {"question": "Pick", "options": ["A", "B", "C"]}}}

    def test_messages_from_strangers_are_ignored(self):
        upd = {"message": {"message_id": 1, "chat": {"id": 99}, "from": {"id": 20}, "text": "hi"}}
        self.assertIsNone(cli.read_event(FakeBot(), upd, self.state))
        upd = {"message": {"message_id": 1, "chat": {"id": 10}, "from": {"id": 99}, "text": "hi"}}
        self.assertIsNone(cli.read_event(FakeBot(), upd, self.state))

    def test_message_from_the_paired_user(self):
        upd = {"message": {"message_id": 1, "chat": {"id": 10}, "from": {"id": 20}, "text": "hi"}}
        self.assertEqual(cli.read_event(FakeBot(), upd, self.state), {"type": "message", "text": "hi"})

    def test_photo_is_downloaded_to_the_inbox(self):
        upd = {"message": {"message_id": 7, "chat": {"id": 10}, "from": {"id": 20},
                           "caption": "look", "photo": [{"file_id": "s", "file_size": 1},
                                                        {"file_id": "b", "file_size": 9}]}}
        bot = FakeBot()
        event = cli.read_event(bot, upd, self.state)
        self.assertEqual(event["text"], "look")
        self.assertTrue(Path(event["files"][0]).exists())
        self.assertEqual(bot.calls[0], ("getFile", {"file_id": "b"}, None))

    def test_poll_answer_maps_to_option_text(self):
        upd = {"poll_answer": {"poll_id": "p1", "user": {"id": 20}, "option_ids": [0, 2]}}
        self.assertEqual(cli.read_event(FakeBot(), upd, self.state),
                         {"type": "poll_answer", "question": "Pick", "chosen": ["A", "C"]})

    def test_unknown_poll_or_retracted_vote_is_ignored(self):
        upd = {"poll_answer": {"poll_id": "nope", "user": {"id": 20}, "option_ids": [0]}}
        self.assertIsNone(cli.read_event(FakeBot(), upd, self.state))
        upd = {"poll_answer": {"poll_id": "p1", "user": {"id": 20}, "option_ids": []}}
        self.assertIsNone(cli.read_event(FakeBot(), upd, self.state))


class SharedState(Base):
    """A long `wait` must not undo what `poll` or `on` saved while it was waiting."""

    def test_wait_keeps_a_poll_and_mode_saved_meanwhile(self):
        store.save({"chat_id": 10, "user_id": 20, "enabled": False, "polls": {}})
        stale = store.load()  # what a wait started earlier holds in memory
        with store.edit() as s:  # meanwhile: telegram-agent on, then a poll
            s["enabled"] = True
            s["polls"]["p9"] = {"question": "Scale?", "options": ["Yes", "No"]}

        class Bot(FakeBot):
            def call(self, method, params=None, files=None, timeout=None):
                if method == "getUpdates":
                    return [{"update_id": 7, "poll_answer": {
                        "poll_id": "p9", "user": {"id": 20}, "option_ids": [0]}}]
                return super().call(method, params, files, timeout)

        events = cli.fetch(Bot(), stale, 0)
        self.assertEqual(events, [{"type": "poll_answer", "question": "Scale?", "chosen": ["Yes"]}])
        saved = store.load()
        self.assertTrue(saved["enabled"])
        self.assertIn("p9", saved["polls"])
        self.assertEqual(saved["offset"], 8)


class Multipart(unittest.TestCase):
    def test_fields_and_file_are_encoded(self):
        with tempfile.NamedTemporaryFile(suffix=".png") as fh:
            fh.write(b"PNGDATA")
            fh.flush()
            body, ctype = api.encode_multipart({"chat_id": 5, "caption": "hi"},
                                               {"photo": Path(fh.name)})
        self.assertIn("multipart/form-data; boundary=", ctype)
        self.assertIn(b'name="chat_id"\r\n\r\n5\r\n', body)
        self.assertIn(b"Content-Type: image/png", body)
        self.assertIn(b"PNGDATA", body)


if __name__ == "__main__":
    unittest.main()
