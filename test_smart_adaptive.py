# -*- coding: utf-8 -*-
"""تست‌های موتور تطبیقی V2: تحلیل پویا، ورود هوشمند، انقضای چندبازه‌ای، خودیادگیری و پنل."""
import asyncio
import json
import os
import random
import tempfile
import time
import types
import unittest
from unittest import mock

os.environ.setdefault("BOT_TOKEN", "test-token-1234567890")
import storage
storage.DB_PATH = os.path.join(tempfile.mkdtemp(), "adaptive_test.db")
storage.init_db()

from strategies.smart_candle_pressure.config import SmartCandleConfig
from strategies.smart_candle_pressure.strategy import SmartCandlePressure
from strategies.smart_candle_pressure.persistence_analyzer import PressurePersistenceAnalyzer
from strategies.smart_candle_pressure.multi_horizon import MultiHorizonPredictor
from strategies.smart_candle_pressure.dynamic_expiry import DynamicExpiryEngine
from strategies.smart_candle_pressure.self_learning import (
    SelfLearningStore, build_trade_record, compute_excursions, evaluate_counterfactuals)

BASE = 1700000100


def _closed_series(n=120, step=0.0004):
    out, p = [], 1.0900
    for i in range(n):
        o = p
        c = p + step
        out.append({"time": BASE - (n - i) * 60, "open": o, "high": c + 0.0002, "low": o - 0.0002, "close": c})
        p = c
    return out


def _decide(cfg, ticks, op, high, low, cur, closed, payout=92, now_off=22, **kw):
    return SmartCandlePressure(cfg).decide(
        asset="EURUSD_otc", candle_open_time=BASE, timeframe_sec=60,
        open_price=op, high=high, low=low, current_price=cur, ticks=ticks,
        closed_candles=closed, payout_pct=payout, m5_dir=kw.get("m5", "CALL"),
        m15_dir=kw.get("m15", "CALL"), now_ts=BASE + now_off,
        predictor=kw.get("predictor"))


def _bull(op, secs=23, step=0.00012):
    return [{"ts": BASE + s, "price": op + s * step} for s in range(secs)]


def _synthetic_ticks(candles=80, seed=42):
    rng = random.Random(seed)
    out, price = [], 1.1000
    for k in range(candles):
        c_open = BASE + k * 60
        op = price
        drift = 0.00018 if k % 2 == 0 else -0.00018
        hi = lo = price
        for s in range(60):
            price += drift + rng.uniform(-0.00003, 0.00003)
            hi = max(hi, price)
            lo = min(lo, price)
            out.append({"asset": "EURUSD_otc", "ts": c_open + s, "candle_open": c_open,
                        "open": op, "high": hi, "low": lo, "price": price, "payout": 90})
    return out


BULL_FEATS = {"pressure_diff": 0.9, "buy_pressure": 0.95, "velocity_bps": 1.5,
              "acceleration_bps": 0.2, "displacement_bps": 8.0, "body_ratio": 0.9,
              "upper_wick_ratio": 0.05, "lower_wick_ratio": 0.05, "close_position": 0.95,
              "elapsed_frac": 0.4, "remaining_frac": 0.6, "tick_freq_10s": 1.0,
              "efficiency": 0.9, "consistency": 1.0, "persistence_growth": 1.0,
              "consecutive_ratio": 0.9, "range_bps": 12.0}


class DynamicAnalysisTests(unittest.TestCase):
    def test_early_strong_ticks_still_collecting(self):
        closed = _closed_series()
        op = closed[-1]["close"]
        ticks = _bull(op, secs=4)
        dec = _decide(SmartCandleConfig(min_score=70, expiry_mode="same_candle"),
                      ticks, op, op + 0.0004, op - 0.0001, ticks[-1]["price"], closed, now_off=3)
        self.assertEqual(dec.action, "NO_TRADE")
        self.assertEqual(dec.analysis_status, "COLLECTING")
        self.assertEqual(dec.entry_action, "WAIT")

    def test_hybrid_without_model_no_trade(self):
        closed = _closed_series()
        op = closed[-1]["close"]
        ticks = _bull(op)
        cur = ticks[-1]["price"]
        dec = _decide(SmartCandleConfig(min_score=70), ticks, op, cur, op - 0.0001, cur, closed)
        self.assertEqual(dec.action, "NO_TRADE")
        self.assertTrue(any("دادهٔ واقعی" in r or "اعتبارسنجی" in r or "افق" in r for r in dec.reasons), dec.reasons)

    def test_exhaustion_waits(self):
        closed = _closed_series()
        op = closed[-1]["close"]
        ticks = []
        price = op
        for s in range(15):
            price = op + s * 0.0003
            ticks.append({"ts": BASE + s, "price": price})
        for s in range(15, 23):
            price += 0.00002
            ticks.append({"ts": BASE + s, "price": price})
        dec = _decide(SmartCandleConfig(min_score=50, expiry_mode="same_candle"),
                      ticks, op, price, op - 0.0001, price, closed)
        self.assertEqual(dec.action, "NO_TRADE")
        self.assertEqual(dec.entry_state, "MOMENTUM_EXHAUSTION", dec.reasons)

    def test_persistence_growing_vs_flat(self):
        closed = _closed_series()
        op = closed[-1]["close"]
        pa_an = PressurePersistenceAnalyzer()
        strat_cfg = SmartCandleConfig()
        from strategies.smart_candle_pressure.pressure_analyzer import PressureAnalyzer
        from strategies.smart_candle_pressure.momentum_analyzer import MomentumAnalyzer
        ticks = _bull(op, secs=12)
        pa = PressureAnalyzer(); pa.reset(BASE)
        for t in ticks:
            pa.add_tick(t["ts"], t["price"])
        pressure = pa.summary(BASE + 11)
        mom = MomentumAnalyzer().analyze(pressure, op, ticks[-1]["price"], 0.001)
        pers = pa_an.analyze(ticks, pressure, mom, {}, {}, None, BASE + 11)
        self.assertGreaterEqual(pers["pressure_consistency"] or 0, 0.99)
        self.assertEqual(pers["dominant_side"], "CALL")
        self.assertTrue(pers["available"])


class MultiHorizonTests(unittest.TestCase):
    def test_no_data_no_prediction(self):
        pred = MultiHorizonPredictor(SmartCandleConfig(mh_min_samples=100))
        self.assertIsNone(pred.predict("15", BULL_FEATS))
        self.assertEqual(pred.validated_count(), 0)

    def test_trains_on_real_ticks_walk_forward(self):
        cfg = SmartCandleConfig(mh_min_samples=100, mh_min_class_samples=20)
        pred = MultiHorizonPredictor(cfg)
        summ = pred.train_from_ticks(_synthetic_ticks(), cfg)
        self.assertTrue(summ["15"]["validated"], summ.get("15"))
        p = pred.predict("15", BULL_FEATS)
        self.assertIsNotNone(p)
        self.assertGreater(p["prob_up"], 0.55)
        # افق‌های دورتر کالیبراسیون ضعیف‌تری دارند؛ دست‌کم یکی نامعتبر/حذف‌شده نیست الزامی نیست
        self.assertGreaterEqual(pred.validated_count(), 3)

    def test_walk_forward_rejects_regime_flip(self):
        cfg = SmartCandleConfig(mh_min_samples=100, mh_min_class_samples=20)
        pred = MultiHorizonPredictor(cfg)
        samples = []
        for i in range(160):
            label = 1 if i < 112 else 0   # رژیم در ۳۰٪ آخر برعکس می‌شود
            samples.append({"ts": BASE + i * 10, "features": dict(BULL_FEATS),
                            "label": label, "draw": False, "horizon_key": "15"})
        summ = pred.train_samples(samples)
        self.assertFalse(summ["15"]["validated"], summ["15"])
        self.assertIsNone(pred.predict("15", BULL_FEATS))

    def test_replace_if_better_gate(self):
        cfg = SmartCandleConfig(mh_min_samples=60, mh_min_class_samples=15)
        good = MultiHorizonPredictor(cfg)
        good.train_from_ticks(_synthetic_ticks(candles=60, seed=7), cfg)
        self.assertGreater(good.validated_count(), 0)
        cur = MultiHorizonPredictor(cfg)
        replaced = cur.replace_if_better(good)
        self.assertTrue(replaced)
        # همان مدل دوباره نباید جایگزین شود (بهتر نیست)
        self.assertEqual(cur.replace_if_better(good), [])


class _StubPredictor:
    def __init__(self, prob_up=0.8, unc=0.05):
        self.prob_up = prob_up
        self.unc = unc

    def predict(self, hk, feats):
        return {"prob_up": self.prob_up, "draw_rate": 0.0, "uncertainty": self.unc,
                "samples": 500, "oos_n": 150, "oos_brier": 0.15, "horizon_key": hk}


class DynamicExpiryTests(unittest.TestCase):
    def test_dynamic_picks_positive_ev_horizon(self):
        cfg = SmartCandleConfig(expiry_mode="dynamic", dynamic_expiry_candidates=[15, 30, 60],
                                mh_uncertainty_penalty=1.0)
        eng = DynamicExpiryEngine(cfg, predictor=_StubPredictor(0.8, 0.05))
        choice, evals, reasons = eng.evaluate(
            side="CALL", payout_pct=90, mh_features=BULL_FEATS,
            candle_open_time=BASE, tf=60, now_ts=BASE + 20, tick_age=0.5)
        self.assertIsNotNone(choice, reasons)
        self.assertIn(choice["duration"], (15, 30, 60))
        self.assertGreater(choice["ev"], 0)
        self.assertAlmostEqual(choice["breakeven"], 1 / 1.9, places=3)

    def test_dynamic_negative_ev_no_trade(self):
        cfg = SmartCandleConfig(expiry_mode="hybrid", dynamic_expiry_candidates=[15, 30])
        eng = DynamicExpiryEngine(cfg, predictor=_StubPredictor(0.45, 0.05))
        choice, evals, reasons = eng.evaluate(
            side="CALL", payout_pct=90, mh_features=BULL_FEATS,
            candle_open_time=BASE, tf=60, now_ts=BASE + 20, tick_age=0.5)
        self.assertIsNone(choice)

    def test_no_predictor_dynamic_no_trade(self):
        cfg = SmartCandleConfig(expiry_mode="dynamic")
        eng = DynamicExpiryEngine(cfg, predictor=None)
        choice, evals, reasons = eng.evaluate(
            side="PUT", payout_pct=90, mh_features=BULL_FEATS,
            candle_open_time=BASE, tf=60, now_ts=BASE + 20, tick_age=0.5)
        self.assertIsNone(choice)
        self.assertTrue(evals)

    def test_candidate_filter_by_broker_bounds(self):
        cfg = SmartCandleConfig(broker_min_expiry=10, broker_max_expiry=60,
                                dynamic_expiry_candidates=[5, 15, 30, 120])
        eng = DynamicExpiryEngine(cfg)
        self.assertEqual(eng.candidate_durations(), [15, 30])


class SelfLearningTests(unittest.TestCase):
    def test_excursions_and_counterfactuals(self):
        t0 = BASE
        path = [(t0, 100.0), (t0 + 10, 101.0), (t0 + 15, 99.0), (t0 + 30, 102.0), (t0 + 60, 103.0)]
        exc = compute_excursions(path, 100.0, "CALL", t0, t0 + 60)
        self.assertEqual(exc["mfe"], 3.0)
        self.assertEqual(exc["mae"], 1.0)
        cf = evaluate_counterfactuals(path, t0, 100.0, "CALL", durations=[15, 30, 60])
        self.assertEqual(cf["15"]["result"], "loss")
        self.assertEqual(cf["30"]["result"], "win")
        self.assertEqual(cf["60"]["result"], "win")

    def test_trade_record_diagnosis_and_journal_roundtrip(self):
        t0 = BASE
        path = [(t0 + s, 100.0 + (s * 0.05 if s <= 20 else 1.0 - (s - 20) * 0.2)) for s in range(0, 61, 5)]
        rec = build_trade_record(
            price_path=path, expiration_duration=15, trade_result="loss",
            asset="EURUSD_otc", market_type="OTC", direction="CALL",
            entry_ts=t0, entry_price=100.0, buy_pressure=90, sell_pressure=10,
            persistence={"pressure_consistency": 0.9, "pressure_duration_sec": 12, "verdicts": ["BUY_GROWING"]},
            momentum_velocity=1.2, volatility=0.8, candle_structure={"body_ratio": 0.8},
            payout=90, entry_state="STRONG_CONTINUATION", prob_win=0.7, ev=0.3,
            scores={"call": 90, "put": 10}, reasons=["تست"], analysis_duration=20)
        self.assertEqual(rec["record_type"], "trade")
        self.assertIn("mfe", rec)
        self.assertEqual(rec["entry_second"], 20.0)
        with tempfile.TemporaryDirectory() as td:
            store = SelfLearningStore(os.path.join(td, "journal.jsonl"))
            store.append_trade(rec)
            loaded = store.load("trade")
            self.assertEqual(len(loaded), 1)
            self.assertEqual(loaded[0]["asset"], "EURUSD_otc")
            hp = store.historical_persistence()
            self.assertEqual(hp["samples"], 1)
            self.assertEqual(hp["avg_duration_sec"], 12)


class AdaptiveBotPanelTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.mkdtemp()
        storage.DB_PATH = os.path.join(self.tmp, "adaptive_bot.db")
        storage.init_db()
        self.chat = 707070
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

    async def test_ai_panel_toggles_and_expiry_modes(self):
        t, kb = await self.press("smart_ai")
        self.assertIn("AI Auto Analysis", t)
        self.assertIn("Self-Learning", t)
        datas = [b.callback_data for row in kb.inline_keyboard for b in row]
        for need in ("smart_tgl_analysis", "smart_tgl_entry", "smart_tgl_expiry",
                     "smart_tgl_pressure", "smart_tgl_learning", "smart_tgl_risk", "smart_expiry"):
            self.assertIn(need, datas)
        # خاموش/روشن تحلیل خودکار ذخیره می‌شود
        await self.press("smart_tgl_analysis")
        self.assertFalse(self.bot._smart_cfg(self.chat).ai_auto_analysis)
        await self.press("smart_tgl_analysis")
        self.assertTrue(self.bot._smart_cfg(self.chat).ai_auto_analysis)
        # چرخه حالت انقضا: hybrid -> same_candle -> dynamic
        self.assertEqual(self.bot._smart_cfg(self.chat).expiry_mode, "hybrid")
        await self.press("smart_expiry")
        self.assertEqual(self.bot._smart_cfg(self.chat).expiry_mode, "same_candle")
        await self.press("smart_expiry")
        self.assertEqual(self.bot._smart_cfg(self.chat).expiry_mode, "dynamic")

    async def test_panel_shows_adaptive_status(self):
        t, _kb = await self.press("smart_panel")
        self.assertIn("تحلیل خودکار", t)
        self.assertIn("هیبرید", t)



class MajorityPressureTests(unittest.TestCase):
    """گزینهٔ سوم شروع: جهت فقط از فشار غالب خرید/فروش (روی دمو، سرِ کندل)."""

    def test_bullish_majority_call_even_with_high_score_gate(self):
        closed = _closed_series()
        op = closed[-1]["close"]
        ticks = _bull(op)
        cur = ticks[-1]["price"]
        cfg = SmartCandleConfig(min_score=95, majority_pressure_mode=True, force_demo=True)
        dec = _decide(cfg, ticks, op, cur, op - 0.0001, cur, closed)
        self.assertEqual(dec.action, "CALL", dec.reasons)
        self.assertEqual(dec.duration, 37)
        self.assertTrue(any("خریداران غالب" in r for r in dec.reasons), dec.reasons)

    def test_bearish_majority_put(self):
        closed = _closed_series(step=-0.0004)
        op = closed[-1]["close"]
        ticks = [{"ts": BASE + s, "price": op - s * 0.00012} for s in range(23)]
        cur = ticks[-1]["price"]
        cfg = SmartCandleConfig(majority_pressure_mode=True, force_demo=True)
        dec = _decide(cfg, ticks, op, op + 0.0001, cur, cur, closed, m5="PUT", m15="PUT")
        self.assertEqual(dec.action, "PUT", dec.reasons)
        self.assertTrue(any("فروشندگان غالب" in r for r in dec.reasons), dec.reasons)

    def test_majority_blocked_when_last_closed_candle_opposite(self):
        closed = _closed_series(step=-0.0004)  # آخرین کندل بسته نزولی
        op = closed[-1]["close"]
        ticks = _bull(op)                      # فشار داخل کندل صعودی است
        cur = ticks[-1]["price"]
        cfg = SmartCandleConfig(majority_pressure_mode=True, force_demo=True)
        dec = _decide(cfg, ticks, op, cur, op - 0.0001, cur, closed)
        self.assertNotEqual(dec.action, "CALL", dec.reasons)
        self.assertTrue(any("کندل بسته‌شده مخالف" in r for r in dec.reasons), dec.reasons)

    def test_majority_no_instant_entry_first_seconds_of_candle(self):
        closed = _closed_series()
        op = closed[-1]["close"]
        ticks = _bull(op)[:8]  # فشار صعودی، ولی فقط ۷ ثانیه از کندل گذشته
        cur = ticks[-1]["price"]
        cfg = SmartCandleConfig(majority_pressure_mode=True, force_demo=True)
        dec = _decide(cfg, ticks, op, cur, op - 0.0001, cur, closed)
        self.assertNotEqual(dec.action, "CALL", dec.reasons)

    def test_weak_pressure_no_trade(self):
        closed = _closed_series()
        op = closed[-1]["close"]
        ticks = [{"ts": BASE + s, "price": op + (0.00005 if s % 2 else -0.00005)} for s in range(23)]
        cfg = SmartCandleConfig(majority_pressure_mode=True, force_demo=True)
        dec = _decide(cfg, ticks, op, op + 0.00006, op - 0.00006, op + 0.00005, closed, m5=None, m15=None)
        self.assertEqual(dec.action, "NO_TRADE")

    def test_majority_htf_veto_blocks_countertrend_bounce(self):
        # سناریوی اسکرین‌شات: حرکت برگشتی سبز کوچک در روند نزولی شدید؛ M5 و M15 هر دو PUT
        closed = _closed_series(step=-0.0004)
        _p = closed[-1]["close"]
        closed[-1] = {"time": closed[-1]["time"], "open": _p - 0.0001, "high": _p + 0.0002, "low": _p - 0.0002, "close": _p}
        op = closed[-1]["close"]
        ticks = _bull(op)
        cur = ticks[-1]["price"]
        cfg = SmartCandleConfig(majority_pressure_mode=True, force_demo=True)
        dec = _decide(cfg, ticks, op, cur, op - 0.0001, cur, closed, m5="PUT", m15="PUT")
        self.assertEqual(dec.action, "NO_TRADE", dec.reasons)
        self.assertTrue(any("روند تایم‌بالا مخالف" in r for r in dec.reasons), dec.reasons)

    def test_majority_closed_trend_guard_blocks_bounce(self):
        closed = _closed_series(n=119, step=-0.004)
        _p = closed[-1]["close"]
        closed.append({"time": BASE, "open": _p, "high": _p + 0.0002, "low": _p - 0.0002, "close": _p + 0.0001})
        op = closed[-1]["close"]
        ticks = _bull(op)
        cur = ticks[-1]["price"]
        cfg = SmartCandleConfig(majority_pressure_mode=True, force_demo=True)
        dec = _decide(cfg, ticks, op, cur, op - 0.0001, cur, closed)  # M5/M15 هم‌جهت CALL
        self.assertEqual(dec.action, "NO_TRADE", dec.reasons)
        self.assertTrue(any("روند کندل‌های بسته مخالف" in r for r in dec.reasons), dec.reasons)

    def test_majority_weak_candle_quality_blocks(self):
        closed = _closed_series()
        op = closed[-1]["close"]
        ticks = _bull(op)
        cur = ticks[-1]["price"]
        cfg = SmartCandleConfig(majority_pressure_mode=True, force_demo=True)
        dec = _decide(cfg, ticks, op, cur + 0.004, op - 0.004, cur, closed)
        self.assertNotEqual(dec.action, "CALL", dec.reasons)
        self.assertTrue(any("بدنهٔ کندل جاری ضعیف" in r for r in dec.reasons), dec.reasons)

    def test_majority_min_ticks_blocks_small_sample(self):
        closed = _closed_series()
        op = closed[-1]["close"]
        ticks = [{"ts": BASE + 11 + s, "price": op + s * 0.00012} for s in range(12)]  # فقط ۱۱ تیک جهت‌دار
        cur = ticks[-1]["price"]
        cfg = SmartCandleConfig(majority_pressure_mode=True, force_demo=True)
        dec = _decide(cfg, ticks, op, cur, op - 0.0001, cur, closed, now_off=22)
        self.assertNotEqual(dec.action, "CALL", dec.reasons)
        self.assertTrue(any("تعداد تیک جهت‌دار کافی نیست" in r for r in dec.reasons), dec.reasons)


class FastStartTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.mkdtemp()
        storage.DB_PATH = os.path.join(self.tmp, "fast_bot.db")
        storage.init_db()
        self.chat = 808080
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

    async def test_chooser_has_third_smart_option(self):
        t, kb = await self.press("toggle_auto")
        datas = [b.callback_data for row in kb.inline_keyboard for b in row]
        self.assertIn("mode_smart", datas)
        self.assertIn("Smart", t)

    async def test_mode_smart_requires_demo(self):
        t, _ = await self.press("mode_smart")
        self.assertIn("فریم دمو", t)
        self.assertNotIn(self.chat, self.bot.smart_tasks)

    async def test_mode_smart_start_same_message_demo_majority(self):
        storage.update_user(self.chat, demo_ssid="fakedemotoken1234567890", exec_account="real")

        async def fake_loop(chat_id, app):
            await asyncio.sleep(3600)

        with mock.patch.object(self.bot, "smart_loop", fake_loop):
            t, _kb = await self.press("mode_smart")
            await asyncio.sleep(0)
        self.assertIn("همین پیام", t)
        self.assertIn(self.chat, self.bot.smart_tasks)
        # پیام فعلی به‌عنوان هدف فید زنده ثبت شد تا پیام جدید باز نشود
        self.assertEqual((self.bot.smart_last.get(self.chat) or {}).get("feed_msg"), 42)
        cfg = self.bot._smart_cfg(self.chat)
        self.assertTrue(cfg.majority_pressure_mode)
        self.assertTrue(cfg.force_demo)
        self.assertEqual(cfg.expiry_mode, "same_candle")

    async def test_connection_selftest_reports_slots(self):
        bot = self.bot
        u_ok = {"demo_ssid": "x" * 32, "real_ssid": "", "uid": 12345,
                "demo_dialect": "token", "real_dialect": "session",
                "demo_lang": "en", "real_lang": "en", "demo_url": "", "real_url": "", "real_region": ""}

        class FakePC:
            simulation = False
            connected_region = "EUROPA"
            _ok = True

            def __init__(self, *a, **k):
                pass

            async def connect(self, timeout=20):
                return FakePC._ok

            async def get_balance(self, timeout=8):
                return "9999"

            async def disconnect(self):
                return None

        with mock.patch.object(bot, "PocketClient", FakePC):
            r_demo = await bot._smart_test_one(u_ok, True)
            self.assertIn("✅ وصل شد", r_demo)
            self.assertIn("EUROPA", r_demo)
            r_real = await bot._smart_test_one(u_ok, False)
            self.assertIn("فریم ثبت نشده", r_real)
            FakePC._ok = False
            r_fail = await bot._smart_test_one(u_ok, True)
            self.assertIn("وصل نشد", r_fail)

    async def test_live_screen_edits_same_message(self):
        t, _kb = await self.press("live_screen")
        self.assertIn("تحلیل زنده", t)



class SmartAssetPickAndCountsTests(unittest.TestCase):
    def test_preferred_liquid_assets_first(self):
        import bot as _bot
        cat = [
            {"asset": "#AAPL_otc", "active": True, "payout": 95, "is_otc": True},
            {"asset": "#MSFT_otc", "active": True, "payout": 94, "is_otc": True},
            {"asset": "GBPUSD_otc", "active": True, "payout": 90, "is_otc": True},
            {"asset": "EURUSD_otc", "active": True, "payout": 92, "is_otc": True},
            {"asset": "USDJPY_otc", "active": True, "payout": 88, "is_otc": True},
            {"asset": "AUDUSD_otc", "active": True, "payout": 87, "is_otc": True},
            {"asset": "USDCAD_otc", "active": True, "payout": 86, "is_otc": True},
            {"asset": "EURGBP_otc", "active": True, "payout": 85, "is_otc": True},
        ]
        picked = _bot._smart_pick_assets(cat, SmartCandleConfig())
        names = [c["asset"] for c in picked]
        self.assertEqual(names[0], "EURUSD_otc")
        self.assertNotIn("#AAPL_otc", names)
        self.assertLessEqual(len(names), 6)

    def test_tick_counts_in_decision(self):
        closed = _closed_series()
        op = closed[-1]["close"]
        ticks = _bull(op)
        cur = ticks[-1]["price"]
        dec = _decide(SmartCandleConfig(min_score=70, expiry_mode="same_candle"),
                      ticks, op, cur, op - 0.0001, cur, closed)
        self.assertEqual(dec.tick_up, 22)
        self.assertEqual(dec.tick_down, 0)
        self.assertTrue(dec.pressure_valid)

    def test_learned_guard_blocks_losing_combo(self):
        import bot as _bot
        from strategies.smart_candle_pressure.self_learning import SelfLearningStore
        with tempfile.TemporaryDirectory() as td:
            _old = _bot._SMART_DATA_DIR
            _bot._SMART_DATA_DIR = td
            try:
                store = SelfLearningStore(os.path.join(td, "smart_journal.jsonl"))
                for _i in range(7):
                    store.append_trade({"record_type": "trade", "asset": "EURUSD_otc",
                                        "selected_direction": "CALL", "trade_result": "loss",
                                        "payout": 90})
                blocked = _bot._smart_learned_block(999, "EURUSD_otc", "CALL")
                self.assertIn("یادگیری ژورنال", blocked)
                self.assertEqual(_bot._smart_learned_block(999, "EURUSD_otc", "PUT"), "")
                self.assertEqual(_bot._smart_learned_block(999, "GBPUSD_otc", "CALL"), "")
            finally:
                _bot._SMART_DATA_DIR = _old



class TickStreamTests(unittest.IsolatedAsyncioTestCase):
    """تیک واقعی استریم: بافر updateStream و صداقت اسنپ‌شات بدون تیک معتبر."""

    async def asyncSetUp(self):
        self.tmp = tempfile.mkdtemp()
        storage.DB_PATH = os.path.join(self.tmp, "tick_bot.db")
        storage.init_db()
        self.chat = 707070
        import bot
        self.bot = bot
        bot.smart_last.pop(self.chat, None)
        bot.smart_tasks.pop(self.chat, None)
        storage.get_user(self.chat)

    async def test_update_stream_ticks_buffered_and_read(self):
        from pocket_client import PocketClient
        import datetime as _dt
        pc = PocketClient()
        handlers = {}

        class FakeClient:
            def add_on(self, event, handler=None, **kw):
                handlers[event] = handler

        pc._install_tick_listener(FakeClient())
        self.assertIn("updateStream", handlers)
        _now = time.time()
        await handlers["updateStream"]([{"asset": "EURUSD_otc", "timestamp": _dt.datetime.fromtimestamp(_now), "value": 1.1000},
                                        {"asset": "EURUSD_otc", "timestamp": _dt.datetime.fromtimestamp(_now + 1), "value": 1.1005}])
        await handlers["updateStream"]([["EURUSD_otc", _now + 2, 1.1010]])
        await handlers["updateStream"]([["EURUSD_otc", _now + 2, 1.1010]])  # تکراری دقیق حذف می‌شود
        ticks = pc.get_ticks("EURUSD_otc", since_ts=_now - 1)
        self.assertEqual(len(ticks), 3)
        self.assertEqual(pc.ticks_received, 3)
        self.assertEqual(pc.tick_stats()["total"], 3)
        self.assertEqual(pc.tick_stats()["assets"], 1)
        await handlers["chafor"]([{"asset": "EURUSD_otc", "value": 1.1}])
        self.assertEqual(pc.chafor_frames_seen, 1)

    def test_htf_lean_from_checks(self):
        bot = self.bot
        self.assertEqual(bot._htf_lean({"direction": "CALL"}), "CALL")
        bear = {"direction": None, "checks": {"bullish": {"a": True, "b": False, "c": False, "d": False, "e": False},
                                              "bearish": {"a": True, "b": True, "c": True, "d": True, "e": False}}}
        self.assertEqual(bot._htf_lean(bear), "PUT")
        bull = {"direction": None, "checks": {"bullish": {"a": True, "b": True, "c": True, "d": True, "e": True},
                                              "bearish": {"a": False, "b": False, "c": False, "d": False, "e": True}}}
        self.assertEqual(bot._htf_lean(bull), "CALL")
        mixed = {"direction": None, "checks": {"bullish": {"a": True, "b": True, "c": True},
                                               "bearish": {"a": True, "b": True, "c": True}}}
        self.assertIsNone(bot._htf_lean(mixed))
        self.assertIsNone(bot._htf_lean(None))

    async def test_snapshot_hides_scores_without_valid_ticks(self):
        bot = self.bot
        bot.smart_last[self.chat] = {
            "exec_real": False,
            "tick_feed": {"total": 0, "assets": 0, "frames": 3, "last_age_sec": None},
            "assets": {"EURUSD_otc": {"pressure": (50.0, 50.0), "pressure_valid": False,
                                      "last_action": "NO_TRADE", "score_call": 8, "score_put": 3,
                                      "last_reasons": ["رنج کندل صفر است؛ بازار مرده/داده ناقص"],
                                      "tick_up": 0, "tick_down": 0, "tick_neutral": 5}}}
        _t = asyncio.create_task(asyncio.sleep(30))
        bot.smart_tasks[self.chat] = _t
        try:
            txt = bot._smart_snapshot_text(self.chat)
        finally:
            _t.cancel()
            bot.smart_tasks.pop(self.chat, None)
        self.assertIn("امتیاز: —", txt)
        self.assertNotIn("CALL 8", txt)
        self.assertIn("هیچ تیک زنده", txt)

class AccountSelectionAndStakeTests(unittest.TestCase):
    def test_effective_real_priority(self):
        import bot
        self.assertTrue(bot._effective_real({"exec_account": "real", "is_demo": 1}))
        self.assertFalse(bot._effective_real({"exec_account": "demo", "is_demo": 0}))
        self.assertTrue(bot._effective_real({"exec_account": "", "is_demo": 0}))
        self.assertFalse(bot._effective_real({"exec_account": "", "is_demo": 1}))

    def test_copy_trading_fully_removed(self):
        import bot
        import pocket_client
        from strategies.smart_candle_pressure.config import SmartCandleConfig
        self.assertFalse(hasattr(bot, "copy_signal_loop"))
        self.assertFalse(hasattr(bot, "copy_tasks"))
        self.assertFalse(hasattr(pocket_client.PocketClient, "pop_signals"))
        self.assertFalse(hasattr(pocket_client.PocketClient, "subscribe_signals"))
        self.assertFalse(hasattr(SmartCandleConfig(), "copy_code_map"))

    def test_fixed_stake_one_dollar(self):
        import bot
        self.assertEqual(bot._stake_amount({"fixed_stake_usd": 1.0}, 247.5, 49498), 1.0)
        self.assertEqual(bot._stake_amount({"fixed_stake_usd": 0}, 247.5, 49498), 247.5)
        self.assertEqual(bot._stake_amount({}, 247.5, 49498), 247.5)
        self.assertEqual(bot._stake_amount({"fixed_stake_usd": 5.0}, 100, 3.0), 3.0)


class PreciseOrderSplitTests(unittest.IsolatedAsyncioTestCase):
    async def test_open_order_returns_immediately_then_result(self):
        from pocket_client import PocketClient
        pc = PocketClient()  # بدون SSID => حالت شبیه‌سازی
        self.assertTrue(pc.simulation)
        _t0 = time.time()
        opened = await pc.open_order("EURUSD_otc", 1.0, "CALL", 2)
        self.assertTrue(opened["ok"], opened)
        self.assertLess(time.time() - _t0, 1.0)  # بازشدن سفارش نباید تا انقضا بلاک شود
        self.assertIn("placed_at", opened)
        res = await pc.await_order_result(opened, 2)
        self.assertTrue(res["ok"], res)
        self.assertIn(res["profit"], (0.8, -1.0))


if __name__ == "__main__":
    unittest.main(verbosity=2)
