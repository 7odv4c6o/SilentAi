"""تست‌های بخش هوش مصنوعی (Google AI Studio / OpenRouter) — بدون کلید واقعی، با شبیه‌سازی HTTP."""
import asyncio
import io
import json
import os
import tempfile
import types
import unittest
import urllib.error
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


def fake_urlopen_ok(req, timeout=None):
    url = req.full_url
    if "generativelanguage" in url:
        return FakeResp({"candidates": [{"content": {"parts": [{"text": "OK"}]}}]})
    return FakeResp({"choices": [{"message": {"content": "OK"}}]})


def fake_urlopen_mixed(req, timeout=None):
    """گوگل خطای 401 می‌دهد، OpenRouter سالم است (برای تست fallback)."""
    url = req.full_url
    if "generativelanguage" in url:
        raise urllib.error.HTTPError(url, 401, "Unauthorized", {},
                                     io.BytesIO(b'{"error":{"message":"bad key"}}'))
    return FakeResp({"choices": [{"message": {"content":
        '{"verdict":"CALL","confidence":80,"summary_fa":"روند صعودی است","reasons_fa":["EMA بالاتر"],"risks_fa":[]}'}}]})


class AIClientTests(unittest.IsolatedAsyncioTestCase):
    async def test_test_provider_google(self):
        with mock.patch("urllib.request.urlopen", fake_urlopen_ok):
            r = await aiclient.test_provider("google", "AIzaFAKEKEY1234567890", "gemini-2.0-flash")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["reply"], "OK")

    async def test_test_provider_openrouter(self):
        with mock.patch("urllib.request.urlopen", fake_urlopen_ok):
            r = await aiclient.test_provider("openrouter", "sk-or-v1-fake1234567890", "google/gemini-2.0-flash-001")
        self.assertTrue(r["ok"], r)

    async def test_http_error_hides_key(self):
        def boom(req, timeout=None):
            raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {},
                                         io.BytesIO(b'bad credential'))
        with mock.patch("urllib.request.urlopen", boom):
            r = await aiclient.test_provider("google", "AIzaSECRETKEY9999", "gemini-2.0-flash")
        self.assertFalse(r["ok"])
        self.assertNotIn("AIzaSECRETKEY9999", str(r["error"]))
        self.assertIn("401", str(r["error"]))

    async def test_analyze_fallback_to_openrouter(self):
        user = {"ai_google_key": "AIzaFAKEKEY1234567890",
                "ai_openrouter_key": "sk-or-v1-fake1234567890",
                "ai_provider": "auto",
                "ai_model_google": "gemini-2.0-flash",
                "ai_model_openrouter": "google/gemini-2.0-flash-001"}
        ctx = aiclient.context_from_analysis("EURUSD_otc", 92, "OTC",
                                             {"direction": "CALL", "setup": "sniper1", "score": 95,
                                              "eligible": True, "checks_passed": ["Liquidity Sweep"],
                                              "indicators": {"price": 1.11, "rsi": 48}})
        with mock.patch("urllib.request.urlopen", fake_urlopen_mixed):
            res = await aiclient.analyze_signal(user, ctx)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["provider"], "openrouter")
        self.assertEqual(res["verdict"]["verdict"], "CALL")
        self.assertEqual(res["verdict"]["confidence"], 80)

    def test_extract_verdict_messy(self):
        raw = 'حتماً! ```json\n{"verdict":"NO_TRADE","confidence":40}\n``` تمام'
        v = aiclient.extract_verdict(raw)
        self.assertEqual(v["verdict"], "NO_TRADE")
        self.assertIsNone(aiclient.extract_verdict("no json here"))

    def test_resolve_keys_precedence(self):
        user = {"ai_google_key": "", "ai_openrouter_key": "sk-or-dbkey1234567890"}
        with mock.patch.dict(os.environ, {"GOOGLE_AI_API_KEY": "AIzaENVKEY1234567890",
                                          "OPENROUTER_API_KEY": "sk-or-envkey1234567890"}):
            keys = aiclient.resolve_keys(user)
        self.assertEqual(keys["google"], ("AIzaENVKEY1234567890", "env"))
        self.assertEqual(keys["openrouter"], ("sk-or-dbkey1234567890", "bot"))

    def test_provider_order_explicit(self):
        user = {"ai_google_key": "AIzaFAKEKEY1234567890", "ai_openrouter_key": "", "ai_provider": "openrouter"}
        self.assertEqual(aiclient.provider_order(user), ["google"])  # پشتیبانِ موجود
        user2 = {"ai_google_key": "", "ai_openrouter_key": "", "ai_provider": "auto"}
        self.assertEqual(aiclient.provider_order(user2), [])

    def test_prompt_contains_real_data(self):
        ctx = aiclient.context_from_analysis("EURUSD_otc", 92, "OTC",
                                             {"direction": "PUT", "score": 88, "eligible": False,
                                              "rejections": ["data stale"],
                                              "indicators": {"price": 1.2, "rsi": 61}})
        p = aiclient.build_prompt(ctx)
        self.assertIn("EURUSD_otc", p)
        self.assertIn("61", p)
        self.assertIn("NO_TRADE", p)
        self.assertIn("NOT win probability", p)


class AIBotTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        storage.DB_PATH = os.path.join(self.tmp.name, "test.db")
        storage.init_db()
        import bot
        self.bot = bot
        self.chat = 555001
        bot.ai_last.pop(self.chat, None)
        bot.sniper_last.pop(self.chat, None)

    async def asyncTearDown(self):
        self.tmp.cleanup()

    async def press(self, data):
        bot = self.bot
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
        upd = types.SimpleNamespace(callback_query=q)
        ctx = types.SimpleNamespace(application=types.SimpleNamespace(bot=None),
                                    user_data=self.bot_ctx_data)
        await bot.on_button(upd, ctx)
        return q.edits[-1] if q.edits else ""

    bot_ctx_data = None

    async def test_panel_and_settings(self):
        self.bot_ctx_data = {}
        t = await self.press("ai_panel")
        self.assertIn("هوش مصنوعی", t)
        self.assertIn("ثبت نشده", t)
        await self.press("ai_prov_or")
        self.assertEqual(storage.get_user(self.chat)["ai_provider"], "openrouter")
        before = storage.get_user(self.chat)["ai_model_google"]
        await self.press("ai_model_google")
        self.assertNotEqual(storage.get_user(self.chat)["ai_model_google"], before)
        await self.press("ai_auto")
        self.assertEqual(storage.get_user(self.chat)["ai_auto_analyze"], 1)

    async def test_token_capture_via_message(self):
        self.bot_ctx_data = {"step": "ai_openrouter"}
        sent = {}

        class Msg:
            text = "sk-or-v1-TESTKEY1234567890abcd"
            deleted = False

            async def reply_text(self, text, reply_markup=None):
                sent["text"] = text

            async def delete(self):
                Msg.deleted = True

        upd = types.SimpleNamespace(
            effective_chat=types.SimpleNamespace(id=self.chat),
            message=Msg())
        ctx = types.SimpleNamespace(user_data=self.bot_ctx_data)
        await self.bot.on_text(upd, ctx)
        self.assertEqual(storage.get_user(self.chat)["ai_openrouter_key"],
                         "sk-or-v1-TESTKEY1234567890abcd")
        self.assertTrue(Msg.deleted)
        self.assertIn("ثبت شد", sent.get("text", ""))
        self.assertNotIn("TESTKEY1234567890abcd", sent.get("text", "").split("ثبت شد:")[-1].split("\n")[0].replace("•••", ""))

    async def test_token_capture_rejects_bad_key(self):
        self.bot_ctx_data = {"step": "ai_openrouter"}
        sent = {}

        class Msg:
            text = "hello"

            async def reply_text(self, text, reply_markup=None):
                sent["text"] = text

            async def delete(self):
                pass

        upd = types.SimpleNamespace(effective_chat=types.SimpleNamespace(id=self.chat), message=Msg())
        ctx = types.SimpleNamespace(user_data=self.bot_ctx_data)
        await self.bot.on_text(upd, ctx)
        self.assertEqual(storage.get_user(self.chat)["ai_openrouter_key"], "")
        self.assertIn("معتبر نیست", sent.get("text", ""))

    async def test_connection_test_callback(self):
        self.bot_ctx_data = {}
        storage.update_user(self.chat, ai_google_key="AIzaFAKEKEY1234567890")
        fake = {"ok": True, "provider": "google", "model": "gemini-2.0-flash",
                "latency": 0.4, "reply": "OK", "error": ""}

        async def fake_test(provider, key, model=None, timeout=25.0):
            return dict(fake)

        with mock.patch.object(self.bot.aiclient, "test_provider", fake_test):
            t = await self.press("ai_test_google")
        self.assertIn("برقرار است", t)
        self.assertNotIn("AIzaFAKEKEY1234567890", t)  # کلید کامل هرگز نمایش داده نمی‌شود
        self.assertIn("AIza•••7890", t)  # فقط ماسک‌شده

    async def test_analyze_callback_uses_last_analysis(self):
        self.bot_ctx_data = {}
        storage.update_user(self.chat, ai_google_key="AIzaFAKEKEY1234567890", ai_provider="google")
        self.bot.sniper_last[self.chat] = {"last_analysis": {
            "asset": "EURUSD_otc", "payout": 92, "market_type": "OTC",
            "direction": "CALL", "setup": "sniper1", "score": 95, "eligible": True,
            "checks_passed": ["Liquidity Sweep", "Bullish Engulfing"],
            "rejections": [], "indicators": {"price": 1.11, "rsi": 48.0, "ema20": 1.109}}}

        async def fake_analyze(user, ctx, timeout=45.0):
            self.assertEqual(ctx["asset"], "EURUSD_otc")
            return {"ok": True, "provider": "google", "model": "gemini-2.0-flash", "latency": 1.2,
                    "verdict": {"verdict": "CALL", "confidence": 82, "summary_fa": "سوگیری صعودی تأیید می‌شود",
                                "reasons_fa": ["روند M5/M15 صعودی"], "risks_fa": ["نزدیکی خبر"]},
                    "raw": "{}", "error": ""}

        with mock.patch.object(self.bot.aiclient, "analyze_signal", fake_analyze):
            t = await self.press("ai_analyze")
        self.assertIn("CALL", t)
        self.assertIn("سوگیری صعودی", t)
        self.assertIn("روند M5/M15 صعودی", t)


if __name__ == "__main__":
    unittest.main(verbosity=2)
