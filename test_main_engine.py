"""تست موتور اصلی جدید: دکمه شروع ترید = Silent Sniper + AI (با AI Gate)؛ موتور کلاسیک از تنظیمات."""
import asyncio
import os
import tempfile
import time as _time
import types
import unittest
from unittest import mock

os.environ.setdefault("TELEGRAM_BOT_TOKEN", "1:test")

import silent_sniper as ss
import storage


class MainEngineTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        storage.DB_PATH = os.path.join(self.tmp.name, "test.db")
        storage.init_db()
        import bot
        self.bot = bot
        self.chat = 880000
        for d in (bot.tasks, bot.sniper_tasks):
            t = d.pop(self.chat, None)
            if t and not t.done():
                t.cancel()

    async def asyncTearDown(self):
        for d in (self.bot.tasks, self.bot.sniper_tasks):
            t = d.pop(self.chat, None)
            if t and not t.done():
                t.cancel()
        self.tmp.cleanup()

    async def press(self, data, chat=None):
        bot = self.bot
        cid = chat or self.chat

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
        upd = types.SimpleNamespace(callback_query=q)
        ctx = types.SimpleNamespace(application=types.SimpleNamespace(bot=None), user_data={})
        await bot.on_button(upd, ctx)
        return q.edits[-1] if q.edits else ("", None)

    def menu_button_texts(self, user):
        kb = self.bot.main_menu(user)
        return [b.text for row in kb.inline_keyboard for b in row]

    def test_defaults_and_menu_label(self):
        u = storage.get_user(self.chat)
        self.assertEqual(u["main_engine"], "sniper")
        self.assertEqual(u["ai_gate"], 1)
        texts = self.menu_button_texts(u)
        self.assertTrue(any("ستاپ Sniper" in t for t in texts), texts)
        storage.update_user(self.chat, main_engine="classic")
        texts = self.menu_button_texts(storage.get_user(self.chat))
        self.assertTrue(any("ستاپ Sniper" in t for t in texts), texts)
        self.assertFalse(any("کلاسیک" in t for t in texts), texts)

    def test_menu_has_timed_and_live_buttons(self):
        u = storage.get_user(self.chat)
        kb = self.bot.main_menu(u)
        datas = [b.callback_data for row in kb.inline_keyboard for b in row]
        self.assertIn("timed_toggle", datas)
        self.assertIn("live_screen", datas)
        texts = self.menu_button_texts(u)
        self.assertTrue(any("تایم شناور" in t for t in texts), texts)
        self.assertTrue(any("تحلیل زنده" in t for t in texts), texts)

    async def test_timed_toggle_flips(self):
        self.assertEqual(int(storage.get_user(self.chat)["timed_entry"]), 1)
        await self.press("timed_toggle")
        self.assertEqual(int(storage.get_user(self.chat)["timed_entry"]), 0)
        await self.press("timed_toggle")
        self.assertEqual(int(storage.get_user(self.chat)["timed_entry"]), 1)

    async def test_live_screen_idle_and_running(self):
        t, kb = await self.press("live_screen")
        self.assertIn("تحلیل فعالی در حال اجرا نیست", t)

        async def _sleep_forever():
            await asyncio.sleep(3600)

        _task = asyncio.create_task(_sleep_forever())
        self.bot.sniper_tasks[self.chat] = _task
        self.bot.sniper_last[self.chat] = {"status": "scanning", "universe": 20, "aligned": 3,
                                           "level": "x", "last_feed": "FEED_FAIL_TEST"}
        try:
            t2, kb2 = await self.press("live_refresh")
            self.assertIn("FEED_FAIL_TEST", t2)
            self.assertIn("Silent Sniper در حال اجراست", t2)
        finally:
            _task.cancel()
            self.bot.sniper_tasks.pop(self.chat, None)
            self.bot.sniper_last.pop(self.chat, None)


    async def test_main_start_shows_mode_choice(self):
        t, kb = await self.press("toggle_auto")
        self.assertIn("با کدام روش ترید کنم؟", t)
        datas = [b.callback_data for row in kb.inline_keyboard for b in row]
        self.assertIn("mode_setup", datas)
        self.assertIn("mode_ai", datas)
        self.assertEqual(storage.get_user(self.chat)["sniper_enabled"], 0)

    async def test_mode_setup_requires_ssid(self):
        t, _ = await self.press("mode_setup")
        self.assertIn("فریم auth", t)
        self.assertEqual(storage.get_user(self.chat)["sniper_enabled"], 0)
        self.assertNotIn(self.chat, self.bot.sniper_tasks)

    async def test_main_start_sniper_and_stop(self):
        storage.update_user(self.chat, demo_ssid="fakedemotoken1234567890")

        async def fake_loop(chat_id, app):
            await asyncio.sleep(3600)

        with mock.patch.object(self.bot, "sniper_loop", fake_loop):
            await self.press("toggle_auto")  # صفحه انتخاب روش
            t, _ = await self.press("mode_setup")
            await asyncio.sleep(0)
            self.assertIn("Silent Sniper", t)
            u = storage.get_user(self.chat)
            self.assertEqual(u["sniper_enabled"], 1)
            self.assertEqual(u["ai_auto_analyze"], 1)
            self.assertIn(self.chat, self.bot.sniper_tasks)
            self.assertFalse(self.bot.sniper_tasks[self.chat].done())
            t2, _ = await self.press("toggle_auto")
            await asyncio.sleep(0)
            self.assertIn("متوقف شد", t2)
            self.assertEqual(storage.get_user(self.chat)["sniper_enabled"], 0)

    async def test_main_start_ignores_stored_classic(self):
        storage.update_user(self.chat, main_engine="classic", is_demo=1)
        t, kb = await self.press("toggle_auto")
        await asyncio.sleep(0)
        self.assertIn("با کدام روش ترید کنم؟", t)
        datas = [b.callback_data for row in kb.inline_keyboard for b in row]
        self.assertIn("mode_setup", datas)
        self.assertIn("mode_ai", datas)
        self.assertEqual(storage.get_user(self.chat)["auto_trade"], 0)
        self.assertNotIn(self.chat, self.bot.tasks)


    async def test_settings_no_engine_toggle(self):
        t, kb = await self.press("settings")
        await asyncio.sleep(0)
        datas = [b.callback_data for row in kb.inline_keyboard for b in row]
        self.assertNotIn("set_engine", datas)
        self.assertNotIn("کلاسیک", t)


    async def _open_with_ai(self, chat, ai_verdict):
        from test_silent_sniper import make_m1_setup1, htf_series
        storage.update_user(chat, ai_google_key="AIzaFAKEKEY1234567890",
                            main_engine="sniper", ai_gate=1, ai_auto_analyze=0, timed_entry=0)
        m1 = make_m1_setup1()
        shift = (int(_time.time()) // 60 * 60) - m1[-1]["time"]
        m1 = [dict(c, time=c["time"] + shift) for c in m1]
        res = ss.analyze_setup1(m1, htf_series(300), htf_series(900), payout=92)
        self.assertTrue(res["eligible"], res["rejections"])
        scan = {"asset": "EURUSD_otc", "payout": 92, "is_otc": True, "market_type": "OTC",
                "analysis": res,
                "entry_candle": {"time": int(_time.time()), "open": m1[-1]["close"],
                                 "high": m1[-1]["close"] + 0.001, "low": m1[-1]["close"] - 0.0001,
                                 "close": m1[-1]["close"] + 0.0006},
                "closed_last": m1[-1]}

        class FakeBot:
            def __init__(self):
                self.sent = []

            async def send_message(self, chat_id, text, reply_markup=None):
                self.sent.append((chat_id, text, reply_markup))
                return types.SimpleNamespace(message_id=888)

            async def edit_message_text(self, *a, **k):
                pass

        calls = {"n": 0}

        async def fake_analyze(user, ctx, timeout=45.0):
            calls["n"] += 1
            return {"ok": True, "provider": "google", "model": "gemini-2.0-flash", "latency": 0.5,
                    "verdict": {"verdict": ai_verdict, "confidence": 75,
                                "summary_fa": "جمع‌بندی AI", "reasons_fa": ["دلیل AI"], "risks_fa": []},
                    "raw": "{}", "error": ""}

        class FakeClient:
            simulation = False

            async def get_balance(self, timeout=8):
                return 1000

            async def place_order(self, asset, amount, direction, duration=60):
                return {"ok": True, "profit": 9.2, "order_id": "T1"}

        app = types.SimpleNamespace(bot=FakeBot())
        with mock.patch.object(self.bot.aiclient, "analyze_signal", fake_analyze):
            tid = await self.bot._open_account_trade(app, chat, storage.get_user(chat), scan, FakeClient())
        return tid, app, calls

    async def test_ai_gate_blocks_no_trade(self):
        tid, app, calls = await self._open_with_ai(880001, "NO_TRADE")
        self.assertIsNone(tid)
        self.assertEqual(app.bot.sent, [])
        self.assertEqual(storage.paper_trades(880001), [])
        rej = storage.last_sniper_rejection(880001)
        self.assertIn("AI Gate", str(rej["reasons"]))

    async def test_ai_gate_blocks_opposite(self):
        tid, app, calls = await self._open_with_ai(880002, "PUT")  # اسنایپر CALL است
        self.assertIsNone(tid)
        self.assertEqual(storage.paper_trades(880002), [])

    async def test_ai_gate_allows_agreement_once(self):
        tid, app, calls = await self._open_with_ai(880003, "CALL")
        self.assertIsNotNone(tid)
        self.assertEqual(calls["n"], 1)  # یک بار تحلیل، بدون درخواست تکراری
        self.assertEqual(len(app.bot.sent), 1)
        self.assertIn("تحلیل AI", app.bot.sent[0][1])
        self.assertIn("CALL", app.bot.sent[0][1])


if __name__ == "__main__":
    unittest.main(verbosity=2)
