"""تست سطوح سخت‌گیری تحلیل (strict/balanced/fast) و سرعت اسکن موازی."""
import os
import tempfile
import time as _time
import types
import unittest
from unittest import mock

os.environ.setdefault("TELEGRAM_BOT_TOKEN", "1:test")

import silent_sniper as ss
import storage
from test_silent_sniper import htf_series, make_m1_setup1


class EngineLevelTests(unittest.TestCase):
    def setUp(self):
        self.m1 = make_m1_setup1()
        self.m5, self.m15 = htf_series(300), htf_series(900)
        self.t5 = ss.trend_for(self.m5, "M5")
        self.t15 = ss.trend_for(self.m15, "M15")
        self.assertEqual(self.t5["direction"], "CALL")
        self.assertEqual(self.t15["direction"], "CALL")

    def test_strict_unchanged(self):
        r = ss.analyze_setup1(self.m1, self.m5, self.m15, payout=92)
        self.assertTrue(r["eligible"], r["rejections"])
        self.assertGreaterEqual(r["score"], 90)

    def test_balanced_allows_neutral_m15(self):
        t15_none = {"direction": None, "indicators": {"adx": 25}}
        r_strict = ss.analyze_setup1(self.m1, None, None, payout=92,
                                     trend5=self.t5, trend15=t15_none)
        self.assertFalse(r_strict["eligible"])
        r = ss.analyze_setup1(self.m1, None, None, payout=92,
                              trend5=self.t5, trend15=t15_none,
                              trend_mode="balanced", min_score=80)
        self.assertTrue(r["eligible"], r["rejections"])
        self.assertEqual(r["direction"], "CALL")
        self.assertGreaterEqual(r["score"], 80)

    def test_fast_allows_only_m15(self):
        t5_none = {"direction": None, "indicators": {}}
        r = ss.analyze_setup1(self.m1, None, None, payout=92,
                              trend5=t5_none, trend15=self.t15,
                              trend_mode="fast", min_score=70)
        self.assertTrue(r["eligible"], r["rejections"])
        self.assertEqual(r["direction"], "CALL")

    def test_fast_still_blocks_conflict(self):
        t15_put = {"direction": "PUT", "indicators": {"adx": 25}}
        r = ss.analyze_setup1(self.m1, None, None, payout=92,
                              trend5=self.t5, trend15=t15_put,
                              trend_mode="fast", min_score=70)
        self.assertFalse(r["eligible"])
        self.assertTrue(any("conflict" in x for x in r["rejections"]))

    def test_lower_min_score_rejects_below(self):
        r = ss.analyze_setup1(self.m1, self.m5, self.m15, payout=92, min_score=99)
        self.assertFalse(r["eligible"])
        self.assertTrue(any("Score" in x for x in r["rejections"]))


class BotLevelTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        storage.DB_PATH = os.path.join(self.tmp.name, "test.db")
        storage.init_db()
        import bot
        self.bot = bot
        self.chat = 991001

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

    def test_default_level_strict(self):
        self.assertEqual(storage.get_user(self.chat)["sniper_level"], "strict")
        self.assertEqual(self.bot._level_cfg(storage.get_user(self.chat))[:2], ("strict", 90))

    async def test_level_cycle(self):
        await self.press("sniper_level")
        self.assertEqual(storage.get_user(self.chat)["sniper_level"], "balanced")
        await self.press("sniper_level")
        self.assertEqual(storage.get_user(self.chat)["sniper_level"], "fast")
        await self.press("sniper_level")
        self.assertEqual(storage.get_user(self.chat)["sniper_level"], "strict")

    async def test_status_shows_duration_and_level(self):
        self.bot.sniper_last[self.chat] = {"time": _time.time(), "duration": 3.5,
                                           "universe": 12, "aligned": 2}
        t = await self.press("sniper_status")
        self.assertIn("3.5", t)
        self.assertIn("مدت آخرین اسکن", t)
        self.assertIn("سطح تحلیل", t)

    async def test_collect_parallel_and_level_gating(self):
        bot = self.bot

        class FakeClient:
            async def get_asset_catalog(self):
                return [{"asset": "EURUSD_otc", "active": True, "payout": 92},
                        {"asset": "GBPUSD_otc", "active": True, "payout": 90}]

            async def get_candles(self, asset, tf=60, count=60, min_count=None, wait_seconds=8):
                return []

        async def fake_htf(client, asset, cache):
            return ({"direction": "CALL", "indicators": {"adx": 25}},
                    {"direction": None, "indicators": {}})

        scanned = []

        def fake_analyze(item, u, t5, t15, m1_all):
            scanned.append(item["asset"])
            return {"asset": item["asset"], "payout": item.get("payout"),
                    "analysis": {"eligible": False, "score": 50}}

        u = storage.get_user(self.chat)
        with mock.patch.object(bot, "_htf_trends", fake_htf), \
                mock.patch.object(bot, "_sniper_analyze_m1", fake_analyze):
            strict_res = await bot._sniper_collect(FakeClient(), u, {})
            self.assertEqual(strict_res["aligned"], 0)   # M15 خنثی => در strict هم‌جهت نیست
            self.assertEqual(len(scanned), 2)            # ولی هر دو ارز اسکن عمیق M1 می‌شوند
            storage.update_user(self.chat, sniper_level="fast")
            fast_res = await bot._sniper_collect(FakeClient(), storage.get_user(self.chat), {})
            self.assertEqual(fast_res["aligned"], 2)     # در fast هر دو هم‌جهت‌اند
            self.assertEqual(len(fast_res["scans"]), 2)
            self.assertIn("duration", fast_res)
            self.assertGreaterEqual(fast_res["duration"], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
