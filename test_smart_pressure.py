# -*- coding: utf-8 -*-
"""تست‌های Smart Candle Pressure V1: منطق خالص، تصمیم، بک‌تست و پنل ربات."""
import asyncio
import json
import os
import tempfile
import time
import types
import unittest
from unittest import mock

os.environ.setdefault("BOT_TOKEN", "test-token-1234567890")
import storage
storage.DB_PATH = os.path.join(tempfile.mkdtemp(), "smart_test.db")
storage.init_db()

from strategies.smart_candle_pressure.config import SmartCandleConfig
from strategies.smart_candle_pressure.pressure_analyzer import PressureAnalyzer
from strategies.smart_candle_pressure.timing_engine import AdaptiveTimingEngine
from strategies.smart_candle_pressure.expiry_engine import SmartExpiryEngine
from strategies.smart_candle_pressure.scoring_engine import ScoringEngine
from strategies.smart_candle_pressure.risk_manager import SmartRiskManager
from strategies.smart_candle_pressure.prediction_model import (
    FEATURE_NAMES, LogisticModel, breakeven_probability, build_features, expected_value)
from strategies.smart_candle_pressure.strategy import SmartCandlePressure
from strategies.smart_candle_pressure.backtester import TickBacktester

BASE = 1700000100  # روی مرز دقیقه


def _closed_series(n=120, start=1.0900, step=0.0004, open_t=BASE):
    out, p = [], start
    for i in range(n):
        o = p
        c = p + step
        out.append({"time": open_t - (n - i) * 60, "open": o, "high": c + 0.0002, "low": o - 0.0002, "close": c})
        p = c
    return out


def _decide(cfg, ticks, open_price, high, low, cur, closed, payout=92, m5="CALL", m15="CALL", now_off=22):
    strat = SmartCandlePressure(cfg)
    return strat.decide(asset="EURUSD_otc", candle_open_time=BASE, timeframe_sec=60,
                        open_price=open_price, high=high, low=low, current_price=cur,
                        ticks=ticks, closed_candles=closed, payout_pct=payout,
                        m5_dir=m5, m15_dir=m15, now_ts=BASE + now_off)


def _bullish_ticks(op, secs=23, step=0.00012):
    return [{"ts": BASE + s, "price": op + s * step} for s in range(secs)]


class PureLogicTests(unittest.TestCase):
    def test_pressure_estimated_rising(self):
        pa = PressureAnalyzer()
        pa.reset(BASE)
        op = 1.1000
        for s in range(12):
            pa.add_tick(BASE + s, op + s * 0.0002)
        sm = pa.summary(BASE + 11)
        self.assertEqual(sm["source"], "estimated")
        self.assertGreater(sm["buy_pressure"], 90)
        self.assertTrue(sm["valid"])

    def test_pressure_real_volume_formulas(self):
        pa = PressureAnalyzer()
        pa.reset(BASE)
        pa.set_real_volume(75, 25)
        stats = pa.real_volume_stats()
        self.assertAlmostEqual(stats["buy_pressure"], 75.0)
        self.assertAlmostEqual(stats["order_flow_imbalance"], 0.5)
        self.assertEqual(stats["volume_delta"], 50.0)
        sm = pa.summary(BASE + 1)
        self.assertEqual(sm["source"], "real")
        self.assertAlmostEqual(sm["buy_pressure"], 75.0)

    def test_pressure_flat_invalid(self):
        pa = PressureAnalyzer()
        pa.reset(BASE)
        for s in range(6):
            pa.add_tick(BASE + s, 1.1000)
        self.assertFalse(pa.summary(BASE + 5)["valid"])

    def test_timing_phases_m1_and_scaling(self):
        te = AdaptiveTimingEngine(SmartCandleConfig())
        self.assertEqual(te.phase(2, 60), "observe")
        self.assertEqual(te.phase(5, 60), "pressure")
        self.assertEqual(te.phase(10, 60), "stability")
        self.assertEqual(te.phase(13, 60), "confirm")
        self.assertEqual(te.phase(20, 60), "entry")
        self.assertEqual(te.phase(40, 60), "closed")
        self.assertTrue(te.entry_allowed(20, 60))
        self.assertEqual(te.phase(100, 300), "entry")  # مقیاس با تایم‌فریم

    def test_expiry_same_candle_and_fixed(self):
        cfg = SmartCandleConfig()
        ee = SmartExpiryEngine(cfg)
        r = ee.compute(BASE, 60, BASE + 22)
        self.assertEqual(r["duration"], 37)
        self.assertEqual(r["target_expiry"], BASE + 60)
        self.assertIsNone(ee.compute(BASE, 60, BASE + 55))  # دیر است
        cfg2 = SmartCandleConfig(expiry_mode="fixed", expiry_fixed_sec=30)
        self.assertEqual(SmartExpiryEngine(cfg2).compute(BASE, 60, BASE + 10)["duration"], 30)

    def test_scoring_weights_sum_and_missing(self):
        cfg = SmartCandleConfig()
        self.assertEqual(sum(cfg.weights.values()), 100)
        total, comps, missing = ScoringEngine(cfg).score_side("CALL", {})
        self.assertEqual(total, 0.0)
        self.assertIn("order_flow", missing)

    def test_ev_math(self):
        self.assertAlmostEqual(breakeven_probability(0.8), 0.5556, places=3)
        self.assertAlmostEqual(expected_value(0.6, 0.8), 0.08)
        self.assertAlmostEqual(expected_value(0.5, 0.8), -0.1)

    def test_features_and_model_unavailable(self):
        cfg = SmartCandleConfig()
        strat = SmartCandlePressure(cfg)
        closed = _closed_series()
        op = closed[-1]["close"]
        dec = _decide(SmartCandleConfig(min_score=70, expiry_mode="same_candle"), _bullish_ticks(op), op, op + 0.003, op - 0.0001,
                      op + 0.0026, closed)
        for k in FEATURE_NAMES:
            self.assertIn(k, dec.features)
        model = LogisticModel()
        self.assertFalse(model.fit([]))
        self.assertIsNone(model.predict_proba(dec.features))

    def test_risk_manager_rules(self):
        cfg = SmartCandleConfig()
        rm = SmartRiskManager(cfg)
        now = BASE + 100000
        ok, _r, amt = rm.check([], 10000, None, "k1", now)
        self.assertTrue(ok)
        self.assertEqual(amt, 50.0)  # ۰.۵٪ از ۱۰۰۰۰
        ok, _r, _a = rm.check([], 10000, {"id": 1}, "k2", now)
        self.assertFalse(ok)  # ترید باز
        dup = [{"signal_key": "k3", "result": "win", "profit": 5, "entry_time": now - 1000, "expiry_time": now - 900}]
        ok, _r, _a = rm.check(dup, 10000, None, "k3", now)
        self.assertFalse(ok)  # تکراری
        day0 = rm._today_start(now)
        losses = [{"signal_key": f"L{i}", "result": "loss", "profit": -50,
                   "entry_time": day0 + 3600 + i * 100, "expiry_time": day0 + 3660 + i * 100} for i in range(3)]
        ok, _r, _a = rm.check(losses, 10000, None, "k9", now)
        self.assertFalse(ok)  # ۳ باخت پیاپی امروز
        # زنجیرهٔ باخت دیروز نباید امروز را قفل کند («توقف امروز» واقعی است، نه قفل همیشگی)
        losses_y = [{"signal_key": f"Y{i}", "result": "loss", "profit": -50,
                     "entry_time": day0 - 1000 - i * 100, "expiry_time": day0 - 900 - i * 100} for i in range(3)]
        ok, _r, _a = rm.check(losses_y, 10000, None, "k9", now)
        self.assertTrue(ok, _r)
        # سقف ۰ = بدون سقف (کول‌داون ممکن است جدا مسدود کند، ولی پیام نباید سقف زنجیره باشد)
        ok, _r, _a = SmartRiskManager(SmartCandleConfig(max_consecutive_losses=0)).check(losses, 10000, None, "k9", now)
        self.assertTrue(ok or "باخت پیاپی" not in _r, _r)
        cfg_k = SmartCandleConfig(kill_switch=True)
        ok, _r, _a = SmartRiskManager(cfg_k).check([], 10000, None, "k9", now)
        self.assertFalse(ok)  # کیل سوییچ


class StrategyDecisionTests(unittest.TestCase):
    def test_strong_bullish_call(self):
        closed = _closed_series()
        op = closed[-1]["close"]
        ticks = _bullish_ticks(op)
        cur = ticks[-1]["price"]
        dec = _decide(SmartCandleConfig(min_score=70, expiry_mode="same_candle"), ticks, op, cur, op - 0.0001, cur, closed)
        self.assertEqual(dec.action, "CALL", dec.reasons)
        self.assertEqual(dec.duration, 37)  # ۶۰-۲۲-۱ سرِ کندل

    def test_strong_bearish_put(self):
        closed = _closed_series(step=-0.0004)
        op = closed[-1]["close"]
        ticks = [{"ts": BASE + s, "price": op - s * 0.00012} for s in range(23)]
        cur = ticks[-1]["price"]
        dec = _decide(SmartCandleConfig(min_score=70, expiry_mode="same_candle"), ticks, op, op + 0.0001, cur, cur, closed,
                      m5="PUT", m15="PUT")
        self.assertEqual(dec.action, "PUT", dec.reasons)

    def test_flat_doji_no_trade(self):
        closed = _closed_series()
        op = closed[-1]["close"]
        ticks = [{"ts": BASE + s, "price": op + (0.00001 if s % 2 else -0.00001)} for s in range(23)]
        dec = _decide(SmartCandleConfig(min_score=70, expiry_mode="same_candle"), ticks, op, op + 0.00002, op - 0.00002, op, closed,
                      m5=None, m15=None)
        self.assertEqual(dec.action, "NO_TRADE")

    def test_late_in_candle_no_trade(self):
        closed = _closed_series()
        op = closed[-1]["close"]
        ticks = _bullish_ticks(op, secs=56, step=0.00006)
        cur = ticks[-1]["price"]
        dec = _decide(SmartCandleConfig(min_score=70, expiry_mode="same_candle"), ticks, op, cur, op - 0.0001, cur, closed, now_off=55)
        self.assertEqual(dec.action, "NO_TRADE")
        self.assertTrue(any(("فرصت" in r) or ("باقی‌مانده" in r) or ("انقضا" in r) for r in dec.reasons), dec.reasons)


class BacktestTests(unittest.TestCase):
    def _synthetic_ticks(self, candles=8):
        out = []
        for k in range(candles):
            c_open = BASE + k * 60
            op = 1.1000 + k * 0.002
            price = op
            for s in range(0, 60):
                price = op + (s / 59.0) * 0.004
                out.append({"asset": "EURUSD_otc", "ts": c_open + s, "candle_open": c_open,
                            "open": op, "high": price, "low": op - 0.0001, "price": price, "payout": 90})
        return out

    def test_insufficient_data_is_honest(self):
        rep = TickBacktester(SmartCandleConfig()).run(ticks=[])
        self.assertFalse(rep["ok"])

    def test_tick_replay_bullish_wins(self):
        cfg = SmartCandleConfig(min_score=50, min_pressure=60)
        rep = TickBacktester(cfg).run(ticks=self._synthetic_ticks())
        self.assertTrue(rep["ok"], rep)
        r15 = rep["by_analysis_second"]["15"]["report"]
        self.assertGreaterEqual(r15["total_trades"], 5)
        self.assertEqual(r15["winrate"], 1.0)
        self.assertIn("winrate_ci95", r15)


class BotPanelTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.mkdtemp()
        storage.DB_PATH = os.path.join(self.tmp, "smart_bot.db")
        storage.init_db()
        self.chat = 606060
        import bot
        self.bot = bot
        self._old_data_dir = bot._SMART_DATA_DIR
        bot._SMART_DATA_DIR = os.path.join(self.tmp, "data")
        os.makedirs(bot._SMART_DATA_DIR, exist_ok=True)
        storage.get_user(self.chat)

    async def asyncTearDown(self):
        for d in (self.bot.smart_tasks, self.bot.sniper_tasks, self.bot.ai_tasks):
            t = d.pop(self.chat, None)
            if t and not t.done():
                t.cancel()
        self.bot._SMART_DATA_DIR = getattr(self, "_old_data_dir", self.bot._SMART_DATA_DIR)
        self.tmp_obj = None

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

    async def test_panel_shows_buttons(self):
        t, kb = await self.press("smart_panel")
        self.assertIn("Smart Candle Pressure", t)
        datas = [b.callback_data for row in kb.inline_keyboard for b in row]
        for need in ("smart_start", "smart_stop", "smart_live", "smart_timing",
                     "smart_expiry", "smart_minscore", "smart_risk", "smart_stats",
                     "smart_history", "smart_backtest", "smart_adv"):
            self.assertIn(need, datas)

    async def test_start_requires_ssid(self):
        t, _kb = await self.press("smart_start")
        self.assertIn("فریم", t)
        self.assertNotIn(self.chat, self.bot.smart_tasks)

    async def test_expiry_cycle_and_kill_switch(self):
        await self.press("smart_expiry")
        cfg = self.bot._smart_cfg(self.chat)
        self.assertEqual(cfg.expiry_mode, "same_candle")  # hybrid -> same_candle
        await self.press("smart_kill")
        self.assertTrue(self.bot._smart_cfg(self.chat).kill_switch)
        t, _kb = await self.press("smart_start")
        self.assertIn("کیل سوییچ", t)
        self.assertNotIn(self.chat, self.bot.smart_tasks)

    async def test_risk_panel_consecutive_cycle(self):
        t, kb = await self.press("smart_risk")
        self.assertIn("حداکثر باخت پیاپی", t)
        datas = [b.callback_data for row in kb.inline_keyboard for b in row]
        self.assertIn("smart_consec", datas)
        await self.press("smart_consec")
        self.assertEqual(self.bot._smart_cfg(self.chat).max_consecutive_losses, 5)
        await self.press("smart_consec")
        self.assertEqual(self.bot._smart_cfg(self.chat).max_consecutive_losses, 8)

    async def test_loop_places_demo_call(self):
        bot = self.bot
        storage.update_user(self.chat, demo_ssid="fakedemotoken1234567890", exec_account="demo",
                            smart_cfg=json.dumps({"min_score": 50, "min_pressure": 60,
                                                  "timing_profile": "balanced",
                                                  "expiry_mode": "same_candle"}))

        class FakeClient:
            simulation = False
            connected_region = "fake"

            def __init__(self):
                self.orders = []
                self._open_t = None
                self._poll = 0

            async def connect(self, timeout=25):
                return True

            async def disconnect(self):
                return None

            async def get_asset_catalog(self):
                return [{"asset": "EURUSD_otc", "active": True, "payout": 92, "is_otc": True}]

            async def get_balance(self, timeout=8):
                return 10000

            def get_ticks(self, asset, since_ts=None):
                # تیک واقعی استریم شبیه‌سازی‌شده: صعودی از ابتدای کندل جاری
                if self._open_t is None:
                    return []
                n = 20
                _now = time.time()
                return [{"ts": _now - (n - i), "price": 1.1000 + i * 0.0002} for i in range(n + 1)]

            async def place_order(self, asset, amount, direction, duration=60):
                self._open_t_at_order = self._open_t
                self.orders.append((asset, amount, direction, duration))
                return {"ok": True, "profit": round(float(amount) * 0.9, 2), "order_id": "SMT1"}

            async def get_candles(self, asset, tf=60, count=60, min_count=None, wait_seconds=8):
                now = time.time()
                if self._open_t is None:
                    self._open_t = int(now) - 18
                if tf == 60 and count <= 3:
                    self._poll += 1
                    # زمان شبیه‌سازی‌شده سریع‌تر می‌گذرد تا گذر کندل در تست دیده شود،
                    # ولی _open_t با ساعت واقعی سازگار می‌ماند (elapsed هر پول حدود ۷ ثانیه جلو می‌رود)
                    _elapsed = (now - self._open_t) + self._poll * 6
                    while _elapsed >= 60:
                        self._open_t += 60
                        _elapsed -= 60
                    self._open_t = int(now - _elapsed)
                    op = 1.1000
                    price = op + min(self._poll, 20) * 0.0002
                    return [{"time": self._open_t - 60, "open": op - 0.0005, "high": op - 0.0001,
                             "low": op - 0.0009, "close": op - 0.0005},
                            {"time": self._open_t, "open": op, "high": price,
                             "low": op - 0.0001, "close": price}]
                if tf == 60:
                    out, p = [], 1.0800
                    for i in range(count):
                        o = p
                        c = p + 0.0004
                        out.append({"time": self._open_t - (count - i) * 60, "open": o,
                                    "high": c + 0.0002, "low": o - 0.0002, "close": c})
                        p = c
                    out.append({"time": self._open_t, "open": 1.1000, "high": 1.1040,
                                "low": 1.0999, "close": 1.1040})
                    return out
                out, p = [], 1.0500
                for i in range(count):
                    o = p
                    c = p + 0.001 * (tf / 60)
                    out.append({"time": int(now // 60 * 60) - (count - i) * tf, "open": o,
                                "high": c + 0.001, "low": o - 0.001, "close": c})
                    p = c
                return out

        class FakeBot:
            def __init__(self):
                self.sent = []
                self.edited = []

            async def send_message(self, chat_id, text, reply_markup=None):
                self.sent.append(text)
                return types.SimpleNamespace(message_id=777)

            async def edit_message_text(self, text, chat_id=None, message_id=None, reply_markup=None):
                self.edited.append(text)

        fake = FakeClient()
        app = types.SimpleNamespace(bot=FakeBot())
        with mock.patch.object(bot, "_make_exec_client", lambda u: fake):
            task = asyncio.create_task(bot.smart_loop(self.chat, app))
            bot.smart_tasks[self.chat] = task
            deadline = time.time() + 12
            while time.time() < deadline and not fake.orders:
                await asyncio.sleep(0.3)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        self.assertTrue(fake.orders, "Smart loop هیچ تریدی ثبت نکرد")
        self.assertEqual(fake.orders[0][2], "CALL")
        rows = [t for t in storage.paper_trades(self.chat) if t.get("setup") == "smart_pressure"]
        self.assertTrue(rows)
        self.assertEqual(rows[-1]["result"], "win")
        self.assertEqual(rows[-1]["entry_time"], fake._open_t_at_order)  # ورود در استارت کندل، نه وسط آن


if __name__ == "__main__":
    unittest.main(verbosity=2)
