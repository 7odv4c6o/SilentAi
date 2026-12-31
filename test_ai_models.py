"""تست انتخاب دستی اسم مدل AI توسط کاربر (متن آزاد) — ذخیره و استفاده واقعی در درخواست."""
import json
import os
import tempfile
import types
import unittest
from unittest import mock

os.environ.setdefault("TELEGRAM_BOT_TOKEN", "1:test")

import ai_client as aiclient
import storage


class FakeResp:
    def __init__(self, payload):
        self._body = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class CustomModelTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        storage.DB_PATH = os.path.join(self.tmp.name, "test.db")
        storage.init_db()
        import bot
        self.bot = bot
        self.chat = 990001
        self.user_data = {}

    async def asyncTearDown(self):
        self.tmp.cleanup()

    async def press(self, data):
        cid = self.chat

        class Q:
            def __init__(self):
                self.message = types.SimpleNamespace(chat_id=cid, message_id=42)
                self.data = data
                self.edits = []

            async def answer(self, *a, **k):
                pass

            async def edit_message_text(self, text, reply_markup=None, **k):
                self.edits.append(text)

        q = Q()
        ctx = types.SimpleNamespace(application=types.SimpleNamespace(bot=None),
                                    user_data=self.user_data)
        await self.bot.on_button(types.SimpleNamespace(callback_query=q), ctx)
        return q.edits[-1] if q.edits else ""

    async def send_text(self, text):
        sent = {}

        class Msg:
            async def reply_text(self, t, reply_markup=None):
                sent["text"] = t

            async def delete(self):
                pass

        upd = types.SimpleNamespace(effective_chat=types.SimpleNamespace(id=self.chat),
                                    message=types.SimpleNamespace(text=text, reply_text=Msg().reply_text, delete=Msg().delete))
        # on_text ابتدا text را از message.text می‌خواند؛ توابع reply/delete جدا
        ctx = types.SimpleNamespace(user_data=self.user_data)
        await self.bot.on_text(upd, ctx)
        return sent.get("text", "")

    async def test_setmodel_button_sets_step(self):
        t = await self.press("ai_setmodel_or")
        self.assertIn("openrouter.ai/models", t)
        self.assertEqual(self.user_data.get("step"), "ai_model_openrouter")
        t = await self.press("ai_setmodel_google")
        self.assertEqual(self.user_data.get("step"), "ai_model_google")

    async def test_custom_openrouter_model_saved(self):
        self.user_data["step"] = "ai_model_openrouter"
        t = await self.send_text("anthropic/claude-3.5-sonnet")
        self.assertIn("ذخیره شد", t)
        self.assertIn("anthropic/claude-3.5-sonnet", t)
        self.assertEqual(storage.get_user(self.chat)["ai_model_openrouter"],
                         "anthropic/claude-3.5-sonnet")
        self.assertIsNone(self.user_data.get("step"))

    async def test_custom_google_model_saved(self):
        self.user_data["step"] = "ai_model_google"
        t = await self.send_text("gemini-2.5-pro")
        self.assertIn("ذخیره شد", t)
        self.assertEqual(storage.get_user(self.chat)["ai_model_google"], "gemini-2.5-pro")
        # در پنل وضعیت هم همان مدل دلخواه نمایش داده می‌شود
        panel = await self.press("ai_panel")
        self.assertIn("gemini-2.5-pro", panel)

    async def test_invalid_model_rejected(self):
        before = storage.get_user(self.chat)["ai_model_openrouter"]
        self.user_data["step"] = "ai_model_openrouter"
        t = await self.send_text("مدل من اینه!!")
        self.assertIn("معتبر نیست", t)
        self.assertEqual(storage.get_user(self.chat)["ai_model_openrouter"], before)
        self.assertEqual(self.user_data.get("step"), "ai_model_openrouter")  # فرصت اصلاح

    async def test_analyze_uses_custom_model(self):
        seen = {}

        def fake_open(req, timeout=None):
            seen["payload"] = json.loads(req.data.decode("utf-8"))
            return FakeResp({"choices": [{"message": {"content":
                '{"verdict":"PUT","confidence":70,"summary_fa":"نزولی","reasons_fa":[],"risks_fa":[]}'}}]})

        user = {"ai_openrouter_key": "sk-or-v1-fake1234567890", "ai_google_key": "",
                "ai_provider": "openrouter", "ai_model_openrouter": "custom/my-model-x1",
                "ai_model_google": "gemini-2.0-flash"}
        ctx = aiclient.context_from_analysis("EURUSD_otc", 90, "OTC",
                                             {"direction": "PUT", "score": 91, "eligible": True})
        with mock.patch("urllib.request.urlopen", fake_open):
            res = await aiclient.analyze_signal(user, ctx)
        self.assertTrue(res["ok"], res)
        self.assertEqual(seen["payload"]["model"], "custom/my-model-x1")
        self.assertEqual(res["model"], "custom/my-model-x1")

    async def test_testconn_uses_custom_google_model(self):
        seen_url = {}

        def fake_open(req, timeout=None):
            seen_url["url"] = req.full_url
            return FakeResp({"candidates": [{"content": {"parts": [{"text": "OK"}]}}]})

        with mock.patch("urllib.request.urlopen", fake_open):
            r = await aiclient.test_provider("google", "AIzaFAKEKEY1234567890", "gemini-2.5-pro")
        self.assertTrue(r["ok"], r)
        self.assertIn("models/gemini-2.5-pro:generateContent", seen_url["url"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
