"""تست صرفه‌جویی سهمیه AI: پیش‌فیلتر محلی + راهنمای 429."""
import os
import tempfile
import types
import unittest
from unittest import mock

os.environ.setdefault("TELEGRAM_BOT_TOKEN", "1:test")

import silent_sniper as ss
import storage
from test_silent_sniper import htf_series, make_m1_setup1


def flat_series(tf, count):
    out = []
    for i in range(count):
        c = 1.1000 + 0.00005 * (1 if i % 2 else -1)
        out.append({"time": 1700000000 + i * tf, "open": c, "high": c + 0.0001,
                    "low": c - 0.0001, "close": c})
    return out


class FlatClient:
    simulation = False

    async def get_candles(self, asset, tf=60, count=60, min_count=None, wait_seconds=8):
        return flat_series(tf, count)


class SetupClient:
    simulation = False

    async def get_candles(self, asset, tf=60, count=60, min_count=None, wait_seconds=8):
        if tf == 60:
            series = make_m1_setup1()
            last = series[-1]
            series = series + [{"time": last["time"] + 60, "open": last["close"],
                                "high": last["close"] + 0.0005, "low": last["close"] - 0.0002,
                                "close": last["close"] + 0.0003}]  # کندل در حال تشکیل
            return series[-count:]
        return htf_series(tf, count=300)[-count:]


class QuotaTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        storage.DB_PATH = os.path.join(self.tmp.name, "test.db")
        storage.init_db()
        import bot
        self.bot = bot
        self.chat = 994001
        storage.update_user(self.chat, ai_google_key="AIzaFAKEKEY1234567890",
                            ai_openrouter_key="sk-or-v1-fake1234567890")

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
        ctx = types.SimpleNamespace(application=types.SimpleNamespace(bot=None), user_data={})
        await self.bot.on_button(types.SimpleNamespace(callback_query=q), ctx)
        return q.edits[-1] if q.edits else ""

    async def test_prefilter_skips_ai_on_flat_market(self):
        calls = {"n": 0}

        async def fake_analyze(user, ctx, timeout=45.0):
            calls["n"] += 1
            return {"ok": True, "provider": "google", "model": "m", "latency": 0.1,
                    "verdict": {"verdict": "NO_TRADE", "confidence": 10}, "raw": "{}", "error": ""}

        u = storage.get_user(self.chat)  # ai_prefilter پیش‌فرض = 1
        self.assertEqual(u["ai_prefilter"], 1)
        item = {"asset": "EURUSD_otc", "payout": 92, "is_otc": True}
        with mock.patch.object(self.bot.aiclient, "analyze_signal", fake_analyze):
            r = await self.bot._ai_eval_asset(FlatClient(), u, item)
        self.assertTrue(r["skipped"], r)
        self.assertEqual(calls["n"], 0)  # هیچ تماسی با AI گرفته نشد

    async def test_prefilter_off_calls_ai(self):
        calls = {"n": 0}

        async def fake_analyze(user, ctx, timeout=45.0):
            calls["n"] += 1
            return {"ok": True, "provider": "google", "model": "m", "latency": 0.1,
                    "verdict": {"verdict": "NO_TRADE", "confidence": 10}, "raw": "{}", "error": ""}

        storage.update_user(self.chat, ai_prefilter=0)
        u = storage.get_user(self.chat)
        item = {"asset": "EURUSD_otc", "payout": 92, "is_otc": True}
        with mock.patch.object(self.bot.aiclient, "analyze_signal", fake_analyze):
            r = await self.bot._ai_eval_asset(FlatClient(), u, item)
        self.assertFalse(r.get("skipped"))
        self.assertEqual(calls["n"], 1)

    async def test_prefilter_passes_good_setup(self):
        calls = {"n": 0}

        async def fake_analyze(user, ctx, timeout=45.0):
            calls["n"] += 1
            return {"ok": True, "provider": "google", "model": "m", "latency": 0.1,
                    "verdict": {"verdict": "CALL", "confidence": 88}, "raw": "{}", "error": ""}

        u = storage.get_user(self.chat)
        item = {"asset": "EURUSD_otc", "payout": 92, "is_otc": True}
        with mock.patch.object(self.bot.aiclient, "analyze_signal", fake_analyze):
            r = await self.bot._ai_eval_asset(SetupClient(), u, item)
        self.assertFalse(r.get("skipped"), r)
        self.assertEqual(calls["n"], 1)
        self.assertEqual(r["res"]["verdict"]["verdict"], "CALL")

    def test_feed_row_for_prefilter_skip(self):
        rows = [{"asset": "EURUSD_otc", "verdict": "بدون تماس با AI", "conf": 41,
                 "conf_label": "امتیاز محلی", "provider": "پیش‌فیلتر اسنایپر", "error": ""}]
        t = self.bot._ai_feed_text(rows)
        self.assertIn("پیش‌فیلتر اسنایپر", t)
        self.assertIn("امتیاز محلی: 41٪", t)

    async def test_429_guidance_in_test_callback(self):
        async def fake_test(provider, key, model=None, timeout=25.0):
            return {"ok": False, "provider": provider, "model": "nvidia/nemotron-3.5-super-vl:free",
                    "latency": 0.4, "reply": "",
                    "error": "HTTP 429 Too Many Requests: Rate limit exceeded: free-models-per-day"}

        with mock.patch.object(self.bot.aiclient, "test_provider", fake_test):
            t = await self.press("ai_test_openrouter")
        self.assertIn("429", t)
        self.assertIn("محدودیت تعداد درخواست", t)
        self.assertIn("۱۰۰۰", t)

    async def test_prefilter_toggle(self):
        await self.press("ai_prefilter")
        self.assertEqual(storage.get_user(self.chat)["ai_prefilter"], 0)
        await self.press("ai_prefilter")
        self.assertEqual(storage.get_user(self.chat)["ai_prefilter"], 1)


if __name__ == "__main__":
    unittest.main(verbosity=1)
