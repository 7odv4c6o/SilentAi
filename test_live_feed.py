"""تست پایش زنده: پیام لحظه‌ای حرکت بین ارزها در حالت ستاپ و AI (بدون اسپم، ویرایش درجا)."""
import asyncio
import os
import tempfile
import time as _time
import types
import unittest
from unittest import mock

os.environ.setdefault("TELEGRAM_BOT_TOKEN", "1:test")

import storage


class FakeBot:
    def __init__(self):
        self.sent = []
        self.edited = []
        self._next = 100

    async def send_message(self, chat_id, text, reply_markup=None):
        self._next += 1
        self.sent.append(text)
        return types.SimpleNamespace(message_id=self._next)

    async def edit_message_text(self, text, chat_id=None, message_id=None, reply_markup=None):
        self.edited.append(text)


class LiveFeedTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        storage.DB_PATH = os.path.join(self.tmp.name, "test.db")
        storage.init_db()
        import bot
        self.bot = bot
        self.chat = 993001
        bot.sniper_last.pop(self.chat, None)
        bot.ai_last.pop(self.chat, None)
        for d in (bot.sniper_tasks, bot.ai_tasks):
            t = d.pop(self.chat, None)
            if t and not t.done():
                t.cancel()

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

    def test_default_feed_on_and_toggle(self):
        self.assertEqual(storage.get_user(self.chat)["live_feed"], 1)

    async def test_feed_toggle_callback(self):
        await self.press("sniper_feed")
        self.assertEqual(storage.get_user(self.chat)["live_feed"], 0)
        await self.press("sniper_feed")
        self.assertEqual(storage.get_user(self.chat)["live_feed"], 1)

    async def test_feed_send_create_edit_skip(self):
        app = types.SimpleNamespace(bot=FakeBot())
        await self.bot._feed_send(app, self.chat, "sniper", "متن یک")
        self.assertEqual(len(app.bot.sent), 1)
        self.assertEqual(app.bot.edited, [])
        await self.bot._feed_send(app, self.chat, "sniper", "متن یک")  # تکراری => هیچ کاری
        self.assertEqual(len(app.bot.sent), 1)
        self.assertEqual(app.bot.edited, [])
        await self.bot._feed_send(app, self.chat, "sniper", "متن دو")
        self.assertEqual(len(app.bot.sent), 1)
        self.assertEqual(app.bot.edited, ["متن دو"])

    async def test_sniper_loop_shows_live_feed(self):
        bot = self.bot
        storage.update_user(self.chat, demo_ssid="fakedemotoken1234567890", sniper_enabled=1)

        class FakeClient:
            simulation = False
            connected_region = "fake"

            async def connect(self, timeout=25):
                return True

            async def disconnect(self):
                return None

            async def get_candles(self, *a, **k):
                return []

        async def fake_collect(client, u, cache):
            return {"min_pay": 90, "universe": 2, "aligned": 1, "duration": 1.2,
                    "level": "x", "trend_mode": "strict", "min_score": 90,
                    "scans": [{"asset": "EURUSD_otc", "payout": 92, "market_type": "OTC",
                               "analysis": {"direction": "CALL", "score": 74, "eligible": False,
                                            "display_only": False, "rejections": ["Score 74 < 90"],
                                            "checks_passed": []},
                               "entry_candle": {}, "closed_last": {}}]}

        app = types.SimpleNamespace(bot=FakeBot())
        with mock.patch.object(bot, "_make_data_client", lambda u: FakeClient()), \
                mock.patch.object(bot, "_sniper_collect", fake_collect):
            task = asyncio.create_task(bot.sniper_loop(self.chat, app))
            bot.sniper_tasks[self.chat] = task
            await asyncio.sleep(1.5)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        all_texts = app.bot.sent + app.bot.edited
        self.assertTrue(any("پایش زنده" in t for t in all_texts), all_texts)
        self.assertTrue(any("EUR/USD" in t and "74" in t for t in all_texts), all_texts)
        self.assertTrue(app.bot.edited, "فید باید درجا ویرایش شود")

    async def test_ai_loop_shows_live_feed_no_trade(self):
        bot = self.bot
        storage.update_user(self.chat, demo_ssid="fakedemotoken1234567890",
                            ai_google_key="AIzaFAKEKEY1234567890", ai_min_conf=70)

        class FakeClient:
            simulation = False
            connected_region = "fake"

            async def connect(self, timeout=25):
                return True

            async def disconnect(self):
                return None

            async def get_asset_catalog(self):
                return [{"asset": "EURUSD_otc", "active": True, "payout": 92, "is_otc": True}]

            async def get_candles(self, asset, tf=60, count=60, min_count=None, wait_seconds=8):
                end = int(_time.time() // tf * tf)
                out, price = [], 1.1000
                for k in range(count):
                    o, c = price, price + 0.0002
                    out.append({"time": end - (count - 1 - k) * tf, "open": o,
                                "high": max(o, c) + 0.0001, "low": min(o, c) - 0.0001, "close": c})
                    price = c
                return out

        async def fake_analyze(user, ctx, timeout=45.0):
            return {"ok": True, "provider": "google", "model": "gemini-2.0-flash", "latency": 0.2,
                    "verdict": {"verdict": "NO_TRADE", "confidence": 30,
                                "summary_fa": "شرایط کافی نیست", "reasons_fa": [], "risks_fa": []},
                    "raw": "{}", "error": ""}

        app = types.SimpleNamespace(bot=FakeBot())
        with mock.patch.object(bot, "_make_data_client", lambda u: FakeClient()), \
                mock.patch.object(bot.aiclient, "analyze_signal", fake_analyze):
            task = asyncio.create_task(bot.ai_trade_loop(self.chat, app))
            bot.ai_tasks[self.chat] = task
            await asyncio.sleep(2.5)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        all_texts = app.bot.sent + app.bot.edited
        self.assertTrue(any("پایش زنده" in t and "EUR/USD" in t for t in all_texts), all_texts)
        self.assertTrue(any("NO_TRADE" in t for t in all_texts), all_texts)
        self.assertIsNone(storage.get_open_paper_trade(self.chat))


if __name__ == "__main__":
    unittest.main(verbosity=1)
