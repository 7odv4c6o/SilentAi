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
            await asyncio.sleep(3.4)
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
                            ai_google_key="AIzaFAKEKEY1234567890", ai_min_conf=70, ai_prefilter=0)

        class FakeClient:
            simulation = False
            connected_region = "fake"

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




class CheckedFeedTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        storage.DB_PATH = os.path.join(self.tmp.name, "test.db")
        storage.init_db()
        import bot
        self.bot = bot
        self.chat = 993777

    async def asyncTearDown(self):
        self.tmp.cleanup()

    async def test_collect_checked_lists_every_asset(self):
        bot = self.bot

        class FakeClient:
            async def get_asset_catalog(self):
                return [{"asset": "EURUSD_otc", "active": True, "payout": 92},
                        {"asset": "GBPUSD_otc", "active": True, "payout": 90}]

            async def get_candles(self, asset, tf=60, count=60, min_count=None, wait_seconds=8):
                return []

        async def fake_htf(client, asset, cache):
            return ({"direction": "CALL", "indicators": {}},
                    {"direction": None, "indicators": {}})

        def fake_analyze(item, u, t5, t15, m1_all):
            return {"asset": item["asset"], "payout": item.get("payout"), "market_type": "OTC",
                    "analysis": {"direction": "CALL", "score": 30, "eligible": False,
                                 "display_only": False, "rejections": ["No liquidity sweep"],
                                 "checks_passed": []},
                    "entry_candle": {}, "closed_last": {}}

        u = storage.get_user(self.chat)  # strict پیش‌فرض
        with mock.patch.object(bot, "_htf_trends", fake_htf), \
                mock.patch.object(bot, "_sniper_analyze_m1", fake_analyze):
            collected = await bot._sniper_collect(FakeClient(), u, {})
        self.assertEqual(collected["aligned"], 0)
        self.assertEqual(len(collected["checked"]), 2)
        self.assertEqual(collected["checked"][0]["t5"], "CALL")
        self.assertIsNone(collected["checked"][0]["t15"])
        feed = bot._sniper_feed_text(collected, u)
        self.assertIn("EUR/USD", feed)
        self.assertIn("GBP/USD", feed)
        self.assertIn("امتیاز 30/100", feed)   # هر دو ارز امتیاز واقعی گرفتند
        self.assertIn("CALL", feed)

    async def test_htf_insufficient_data_not_long_cached(self):
        bot = self.bot
        from test_silent_sniper import htf_series

        class CountingClient:
            def __init__(self, sufficient):
                self.calls = 0
                self.sufficient = sufficient

            async def get_candles(self, asset, tf=60, count=60, min_count=None, wait_seconds=8):
                self.calls += 1
                if not self.sufficient:
                    return []
                return htf_series(tf, count=300)[-count:] if count <= 300 else htf_series(tf, count=300)

        cache = {}
        empty = CountingClient(False)
        await bot._htf_trends(empty, "EURUSD_otc", cache)
        _exp = cache["EURUSD_otc"]["expires"]
        self.assertLess(_exp - _time.time(), 60)  # داده ناکافی فقط ۲۰ ثانیه کش می‌شود (نه ۴ دقیقه)
        await bot._htf_trends(empty, "EURUSD_otc", cache)
        self.assertEqual(empty.calls, 2)

        cache2 = {}
        full = CountingClient(True)
        _full_cache_ref = cache2
        await bot._htf_trends(full, "EURUSD_otc", cache2)
        self.assertGreater(cache2["EURUSD_otc"]["expires"] - _time.time(), 60)
        n1 = full.calls
        await bot._htf_trends(full, "EURUSD_otc", cache2)
        self.assertEqual(full.calls, n1)  # داده کافی کش می‌شود




class HistoryFixTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        storage.DB_PATH = os.path.join(self.tmp.name, "test.db")
        storage.init_db()
        import bot
        self.bot = bot
        self.chat = 993888

    async def asyncTearDown(self):
        self.tmp.cleanup()

    def test_history_offset_scales_with_timeframe(self):
        from pocket_client import _history_offset
        self.assertEqual(_history_offset(60, 60), 9000)          # رفتار قبلی M1 حفظ شد
        self.assertGreaterEqual(_history_offset(420, 300), 420 * 300)
        self.assertGreaterEqual(_history_offset(420, 900), 420 * 900)
        self.assertLessEqual(_history_offset(100000, 900), 45 * 86400)

    def test_feed_shows_candle_counts_when_data_low(self):
        collected = {"duration": 8.0, "universe": 1, "aligned": 0, "scans": [],
                     "checked": [{"asset": "EURUSD_otc", "payout": 92, "t5": None, "t15": None,
                                  "n5": 42, "n15": 10, "why5": "داده کم (42 کندل)",
                                  "why15": "داده کم (10 کندل)", "aligned": False}]}
        feed = self.bot._sniper_feed_text(collected, storage.get_user(self.chat))
        self.assertIn("42 کندل", feed)
        self.assertIn("10 کندل", feed)

    def test_trend_why_insufficient(self):
        import silent_sniper as ss
        from test_silent_sniper import htf_series
        t = ss.trend_for(htf_series(300, count=50), "M5")
        self.assertIsNone(t["direction"])
        self.assertEqual(self.bot._trend_why(t, 50), "داده کم (50 کندل)")

    def test_history_pages_for_m15(self):
        from pocket_client import _history_pages
        pages = _history_pages(420, 900, now=1700000400)
        self.assertEqual(len(pages), 3)
        anchors = [a for a, _o in pages]
        self.assertEqual(anchors[0] - anchors[1], 150 * 900)
        self.assertEqual(anchors[1] - anchors[2], 150 * 900)
        for _a, off in pages:
            self.assertGreaterEqual(off, 150 * 900)
        self.assertEqual(len(_history_pages(60, 60, now=1700000400)), 1)
        self.assertEqual(len(_history_pages(170, 60, now=1700000400)), 2)

    async def test_htf_trends_attaches_counts(self):
        from test_silent_sniper import htf_series

        class FullClient:
            async def get_candles(self, asset, tf=60, count=60, min_count=None, wait_seconds=8):
                return htf_series(tf, count=300)[-count:] if count <= 300 else htf_series(tf, count=300)

        t5, t15 = await self.bot._htf_trends(FullClient(), "EURUSD_otc", {})
        self.assertGreaterEqual(t5.get("_n", 0), 215)
        self.assertGreaterEqual(t15.get("_n", 0), 215)


class LoopResilienceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        storage.DB_PATH = os.path.join(self.tmp.name, "test.db")
        storage.init_db()
        import bot
        self.bot = bot
        self.chat = 993555
        bot.sniper_last.pop(self.chat, None)

    async def asyncTearDown(self):
        t = self.bot.sniper_tasks.pop(self.chat, None)
        if t and not t.done():
            t.cancel()
        self.tmp.cleanup()

    async def test_on_error_suppresses_timedout(self):
        from telegram.error import TimedOut
        sent = []

        class FakeBot:
            async def send_message(self, chat_id, text):
                sent.append(text)

        upd = types.SimpleNamespace(effective_chat=types.SimpleNamespace(id=self.chat),
                                    callback_query=None)
        ctx = types.SimpleNamespace(error=TimedOut("Timed out"), bot=FakeBot())
        await self.bot.on_error(upd, ctx)
        self.assertEqual(sent, [])

    async def test_on_error_reports_generic(self):
        sent = []

        class FakeBot:
            async def send_message(self, chat_id, text):
                sent.append(text)

        upd = types.SimpleNamespace(effective_chat=types.SimpleNamespace(id=self.chat),
                                    callback_query=None)
        ctx = types.SimpleNamespace(error=ValueError("boom"), bot=FakeBot())
        await self.bot.on_error(upd, ctx)
        self.assertEqual(len(sent), 1)
        self.assertIn("ValueError", sent[0])

    async def test_sniper_loop_survives_collect_error(self):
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

        calls = {"n": 0}

        async def flaky_collect(client, u, cache):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("transient boom")
            return {"min_pay": 90, "universe": 1, "aligned": 0, "duration": 0.5,
                    "level": "x", "trend_mode": "balanced", "min_score": 80,
                    "checked": [{"asset": "EURUSD_otc", "payout": 92, "t5": "CALL",
                                 "t15": None, "aligned": True, "n5": 300, "n15": 250,
                                 "why5": "", "why15": ""}],
                    "scans": []}

        app = types.SimpleNamespace(bot=FakeBot())
        with mock.patch.object(bot, "_make_data_client", lambda u: FakeClient()), \
                mock.patch.object(bot, "_sniper_collect", flaky_collect):
            task = asyncio.create_task(bot.sniper_loop(self.chat, app))
            bot.sniper_tasks[self.chat] = task
            await asyncio.sleep(4.5)
            alive = not task.done()
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        self.assertTrue(alive, "حلقه نباید با یک خطای موقت بمیرد")
        self.assertGreaterEqual(calls["n"], 2)
        all_texts = app.bot.sent + app.bot.edited
        self.assertTrue(any("EUR/USD" in t for t in all_texts), all_texts)

if __name__ == "__main__":
    unittest.main(verbosity=1)


class FeedErrorDisplayTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        storage.DB_PATH = os.path.join(self.tmp.name, "test.db")
        storage.init_db()
        import bot
        self.bot = bot
        self.chat = 993099

    async def asyncTearDown(self):
        self.tmp.cleanup()

    def test_ai_feed_shows_error(self):
        rows = [{"asset": "EURUSD_otc", "verdict": "UNKNOWN", "conf": 0, "provider": "",
                 "error": "HTTP 401 Unauthorized: API key not valid"}]
        t = self.bot._ai_feed_text(rows)
        self.assertIn("UNKNOWN", t)
        self.assertIn("401", t)
        self.assertIn("⚠️", t)

    async def test_status_shows_last_error(self):
        self.bot.ai_last[self.chat] = {"last_error": "HTTP 404 model not found"}
        txt = self.bot._ai_status_text(storage.get_user(self.chat), self.chat)
        self.assertIn("آخرین خطای AI", txt)
        self.assertIn("404", txt)
