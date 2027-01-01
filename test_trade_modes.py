"""تست دو حالت ترید: با ستاپ / با هوش مصنوعی — انتخاب روش از دکمه اصلی و بازشدن ترید AI."""
import asyncio
import os
import tempfile
import time as _time
import types
import unittest
from unittest import mock

os.environ.setdefault("TELEGRAM_BOT_TOKEN", "1:test")

import storage


class TradeModeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        storage.DB_PATH = os.path.join(self.tmp.name, "test.db")
        storage.init_db()
        import bot
        self.bot = bot
        self.chat = 992001
        for d in (bot.tasks, bot.sniper_tasks, bot.ai_tasks):
            t = d.pop(self.chat, None)
            if t and not t.done():
                t.cancel()
        bot.ai_last.pop(self.chat, None)

    async def asyncTearDown(self):
        for d in (self.bot.tasks, self.bot.sniper_tasks, self.bot.ai_tasks):
            t = d.pop(self.chat, None)
            if t and not t.done():
                t.cancel()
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
                self.edits.append((text, reply_markup))

        q = Q()
        ctx = types.SimpleNamespace(application=types.SimpleNamespace(bot=None), user_data={})
        await self.bot.on_button(types.SimpleNamespace(callback_query=q), ctx)
        return q.edits[-1] if q.edits else ("", None)

    def test_defaults(self):
        u = storage.get_user(self.chat)
        self.assertEqual(u["trade_mode"], "setup")
        self.assertEqual(u["ai_min_conf"], 70)

    async def test_mode_ai_requires_key(self):
        storage.update_user(self.chat, demo_ssid="fakedemotoken1234567890")
        await self.press("toggle_auto")
        t, _ = await self.press("mode_ai")
        self.assertIn("کلید AI", t)
        self.assertNotIn(self.chat, self.bot.ai_tasks)

    async def test_mode_ai_requires_ssid(self):
        storage.update_user(self.chat, ai_google_key="AIzaFAKEKEY1234567890")
        t, _ = await self.press("mode_ai")
        self.assertIn("فریم auth", t)
        self.assertNotIn(self.chat, self.bot.ai_tasks)

    async def test_mode_ai_start_and_stop(self):
        storage.update_user(self.chat, ai_google_key="AIzaFAKEKEY1234567890",
                            demo_ssid="fakedemotoken1234567890")

        async def fake_loop(chat_id, app):
            await asyncio.sleep(3600)

        with mock.patch.object(self.bot, "ai_trade_loop", fake_loop):
            t, _ = await self.press("mode_ai")
            await asyncio.sleep(0)
            self.assertIn("هوش مصنوعی شروع شد", t)
            self.assertEqual(storage.get_user(self.chat)["trade_mode"], "ai")
            self.assertIn(self.chat, self.bot.ai_tasks)
            self.assertFalse(self.bot.ai_tasks[self.chat].done())
            t2, _ = await self.press("toggle_auto")  # توقف مستقیم بدون پرسیدن روش
            await asyncio.sleep(0)
            self.assertIn("متوقف شد", t2)

    async def test_ai_minconf_cycle(self):
        await self.press("ai_minconf")
        self.assertEqual(storage.get_user(self.chat)["ai_min_conf"], 80)
        await self.press("ai_minconf")
        self.assertEqual(storage.get_user(self.chat)["ai_min_conf"], 60)
        await self.press("ai_minconf")
        self.assertEqual(storage.get_user(self.chat)["ai_min_conf"], 70)

    async def test_ai_loop_opens_account_trade(self):
        bot = self.bot
        storage.update_user(self.chat, ai_google_key="AIzaFAKEKEY1234567890",
                            demo_ssid="fakedemotoken1234567890", ai_min_conf=70, ai_prefilter=0, timed_entry=0)

        class FakeClient:
            simulation = False
            connected_region = "fake-region"

            async def connect(self, timeout=25):
                return True

            async def disconnect(self):
                return None

            async def get_balance(self, timeout=8):
                return 1000

            async def place_order(self, asset, amount, direction, duration=60):
                return {"ok": True, "profit": 9.2, "order_id": "T1"}

            async def get_asset_catalog(self):
                return [{"asset": "EURUSD_otc", "active": True, "payout": 92, "is_otc": True}]

            async def get_candles(self, asset, tf=60, count=60, min_count=None, wait_seconds=8):
                end = int(_time.time() // tf * tf)
                out = []
                price = 1.1000
                for k in range(count):
                    o = price
                    c = price + 0.0002
                    out.append({"time": end - (count - 1 - k) * tf, "open": o,
                                "high": max(o, c) + 0.0001, "low": min(o, c) - 0.0001, "close": c})
                    price = c
                return out

        class FakeBot:
            def __init__(self):
                self.sent = []

            async def send_message(self, chat_id, text, reply_markup=None):
                self.sent.append(text)
                return types.SimpleNamespace(message_id=555)

            async def edit_message_text(self, *a, **k):
                pass

        async def fake_analyze(user, ctx, timeout=45.0):
            return {"ok": True, "provider": "google", "model": "gemini-2.0-flash", "latency": 0.3,
                    "verdict": {"verdict": "CALL", "confidence": 85,
                                "summary_fa": "سوگیری صعودی از نگاه AI",
                                "reasons_fa": ["روند صعودی در داده واقعی"], "risks_fa": []},
                    "raw": "{}", "error": ""}

        app = types.SimpleNamespace(bot=FakeBot())
        fake_client = FakeClient()
        with mock.patch.object(bot, "_make_data_client", lambda u: fake_client), \
                mock.patch.object(bot.aiclient, "analyze_signal", fake_analyze):
            task = asyncio.create_task(bot.ai_trade_loop(self.chat, app))
            bot.ai_tasks[self.chat] = task
            deadline = _time.time() + 10
            trade = None
            while _time.time() < deadline:
                rows = [t for t in storage.paper_trades(self.chat) if t.get("setup") == "ai"]
                trade = rows[-1] if rows else None
                if trade:
                    break
                await asyncio.sleep(0.2)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        self.assertIsNotNone(trade, "معامله AI باز نشد")
        self.assertEqual(trade["setup"], "ai")
        self.assertEqual(trade["direction"], "CALL")
        self.assertEqual(float(trade["expiry_time"]) - float(trade["entry_time"]), 60)
        self.assertTrue(any("AI TRADE" in t for t in app.bot.sent), app.bot.sent)
        self.assertTrue(any("هوش مصنوعی" in t for t in app.bot.sent))
        scan = (bot.ai_last.get(self.chat, {}) or {}).get("ai_scan") or {}
        self.assertGreaterEqual(scan.get("candidates", 0), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
