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

    def test_weak_pressure_no_trade(self):
        closed = _closed_series()
        op = closed[-1]["close"]
        ticks = [{"ts": BASE + s, "price": op + (0.00005 if s % 2 else -0.00005)} for s in range(23)]
        cfg = SmartCandleConfig(majority_pressure_mode=True, force_demo=True)
        dec = _decide(cfg, ticks, op, op + 0.00006, op - 0.00006, op + 0.00005, closed, m5=None, m15=None)
        self.assertEqual(dec.action, "NO_TRADE")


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



class SignalParserTests(unittest.TestCase):
    def test_parse_copy_signal_from_screenshot_shape(self):
        from pocket_client import parse_signal_payloads, normalize_signal_asset
        self.assertEqual(normalize_signal_asset("EUR/HUF OTC"), "EURHUF_otc")
        self.assertEqual(normalize_signal_asset("#AAPL OTC"), "AAPL_otc")
        out = parse_signal_payloads({"asset": "EUR/HUF OTC", "direction": "sell",
                                     "duration": 60, "amount": 1, "id": "sig-1"})
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["asset"], "EURHUF_otc")
        self.assertEqual(out[0]["direction"], "PUT")
        self.assertEqual(out[0]["duration"], 60)

    def test_non_signal_frames_ignored(self):
        from pocket_client import parse_signal_payloads
        self.assertEqual(parse_signal_payloads({"candles": [{"open": 1, "close": 2}]}), [])
        self.assertEqual(parse_signal_payloads({"event": "updateStream", "data": {"open": 1}}), [])
        out = parse_signal_payloads([{"symbol": "GBPUSD_otc", "type": "buy", "expiry_time": 1893456000}])
        self.assertEqual(out[0]["direction"], "CALL")
        self.assertEqual(out[0]["expiry_ts"], 1893456000.0)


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


class CopySignalLoopTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.mkdtemp()
        storage.DB_PATH = os.path.join(self.tmp, "copy_bot.db")
        storage.init_db()
        self.chat = 909090
        import bot
        self.bot = bot
        self._old_data_dir = bot._SMART_DATA_DIR
        bot._SMART_DATA_DIR = os.path.join(self.tmp, "data")
        os.makedirs(bot._SMART_DATA_DIR, exist_ok=True)
        storage.get_user(self.chat)
        storage.update_user(self.chat, demo_ssid="fakedemotoken1234567890", exec_account="demo")

    async def asyncTearDown(self):
        for d in (self.bot.copy_tasks, self.bot.smart_tasks, self.bot.sniper_tasks, self.bot.ai_tasks):
            t = d.pop(self.chat, None)
            if t and not t.done():
                t.cancel()
        self.bot._SMART_DATA_DIR = getattr(self, "_old_data_dir", self.bot._SMART_DATA_DIR)

    def _fake_client(self, signals):
        bot_mod = self.bot

        class FakeClient:
            simulation = False
            connected_region = "fake"
            signal_frames_seen = 3

            def __init__(self):
                self.orders = []
                self._sigs = list(signals)

            async def connect(self, timeout=15):
                return True

            async def disconnect(self):
                return None

            async def get_asset_catalog(self):
                return [{"asset": "EURHUF_otc", "active": True, "payout": 85, "is_otc": True}]

            async def get_balance(self, timeout=8):
                return 10000

            def pop_signals(self):
                out, self._sigs = self._sigs, []
                return out

            async def get_candles(self, asset, tf=60, count=60, min_count=None, wait_seconds=8):
                return [{"time": int(time.time()) - 60, "open": 1.1, "high": 1.101, "low": 1.099, "close": 1.1}]

            async def place_order(self, asset, amount, direction, duration=60):
                self.orders.append((asset, amount, direction, duration))
                return {"ok": True, "profit": round(float(amount) * 0.85, 2), "order_id": "CPY1"}

        return FakeClient()

    async def _run_loop(self, fake, seconds=6):
        class FakeBot:
            def __init__(self):
                self.sent = []
                self.edited = []

            async def send_message(self, chat_id, text, reply_markup=None):
                self.sent.append(text)
                return types.SimpleNamespace(message_id=888)

            async def edit_message_text(self, text, chat_id=None, message_id=None, reply_markup=None):
                self.edited.append(text)

        app = types.SimpleNamespace(bot=FakeBot())
        with mock.patch.object(self.bot, "_make_exec_client", lambda u: fake):
            task = asyncio.create_task(self.bot.copy_signal_loop(self.chat, app))
            self.bot.copy_tasks[self.chat] = task
            deadline = time.time() + seconds
            while time.time() < deadline:
                if fake.orders or (self.bot.copy_last.get(self.chat) or {}).get("n_skipped"):
                    break
                await asyncio.sleep(0.3)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        return app

    async def test_fresh_signal_copied_with_its_duration(self):
        sig = {"asset": "EURHUF_otc", "asset_raw": "EUR/HUF OTC", "direction": "PUT",
               "amount": 1.0, "duration": 30, "expiry_ts": None, "remaining": None,
               "signal_id": "fresh-1", "_received_ts": time.time()}
        fake = self._fake_client([sig])
        await self._run_loop(fake)
        self.assertTrue(fake.orders, "fresh signal was not copied")
        self.assertEqual(fake.orders[0][0], "EURHUF_otc")
        self.assertEqual(fake.orders[0][2], "PUT")
        self.assertEqual(fake.orders[0][3], 30)
        rows = [t for t in storage.paper_trades(self.chat) if t.get("setup") == "copy_signal"]
        self.assertTrue(rows)
        self.assertEqual(rows[-1]["result"], "win")

    async def test_stale_signal_skipped_by_arrival_time(self):
        sig = {"asset": "EURHUF_otc", "asset_raw": "EUR/HUF OTC", "direction": "CALL",
               "amount": 1.0, "duration": 60, "expiry_ts": None, "remaining": None,
               "signal_id": "stale-1", "_received_ts": time.time() - 300}
        fake = self._fake_client([sig])
        await self._run_loop(fake, seconds=5)
        self.assertEqual(fake.orders, [])
        self.assertGreaterEqual((self.bot.copy_last.get(self.chat) or {}).get("n_skipped", 0), 1)


    async def test_feed_transition_code1_copied_as_call_60s(self):
        tr = {"ts": time.time(), "asset": "EURHUF_otc", "asset_raw": "EUR/HUF OTC",
              "tf_min": 1, "code": 1, "prev_code": 0, "price": 1.1,
              "event": "signals/update", "initial": False}
        fake = self._fake_client([])
        fake.pop_signal_transitions = lambda: [dict(tr)]
        await self._run_loop(fake)
        self.assertTrue(fake.orders, "code-1 transition was not copied")
        self.assertEqual(fake.orders[0], ("EURHUF_otc", fake.orders[0][1], "CALL", 60))

    async def test_feed_transition_blocked_on_real_until_confirmed(self):
        storage.update_user(self.chat, real_ssid="fakerealtoken123456789012345", exec_account="real")
        tr = {"ts": time.time(), "asset": "EURHUF_otc", "asset_raw": "EUR/HUF OTC",
              "tf_min": 1, "code": 2, "prev_code": 0, "price": 1.1,
              "event": "signals/update", "initial": False}
        fake = self._fake_client([])
        fake.pop_signal_transitions = lambda: [dict(tr)]
        await self._run_loop(fake, seconds=4)
        self.assertEqual(fake.orders, [])
        self.assertGreaterEqual((self.bot.copy_last.get(self.chat) or {}).get("observer_n", 0), 1)

    def test_copy_code_map_defaults_hypothesis(self):
        from strategies.smart_candle_pressure.config import SmartCandleConfig
        cfg = SmartCandleConfig()
        self.assertEqual(cfg.copy_code_map, {"1": "CALL", "2": "PUT", "3": "CALL", "4": "PUT"})
        self.assertFalse(cfg.copy_code_confirmed)
        cfg2 = SmartCandleConfig.from_dict({"copy_code_map": {}})
        self.assertEqual(cfg2.copy_code_map, {})  # ذخیرهٔ قدیمی خالی؛ bot هنگام اجرا فرضیه را جایگزین می‌کند

    async def test_account_selector_demo_then_real_confirm(self):
        # دمو: force_demo و اسلات دمو
        cid = self.chat

        class Q:
            def __init__(self):
                self.message = types.SimpleNamespace(chat_id=cid, message_id=42)
                self.data = ""
                self.edits = []

            async def answer(self, *a, **k):
                pass

            async def edit_message_text(self, text, reply_markup=None, **k):
                self.edits.append((text, reply_markup))

        async def press(data):
            q = Q()
            q.data = data
            ctx = types.SimpleNamespace(application=types.SimpleNamespace(bot=None), user_data={})
            await self.bot.on_button(types.SimpleNamespace(callback_query=q), ctx)
            return q.edits[-1] if q.edits else ("", None)

        t, _ = await press("smart_acc_demo")
        self.assertIn("دمو تنظیم شد", t)
        self.assertEqual(storage.get_user(cid).get("exec_account"), "demo")
        self.assertTrue(self.bot._smart_cfg(cid).force_demo)
        t, _ = await press("smart_acc_real")
        self.assertIn("تأیید", t)
        self.assertEqual(storage.get_user(cid).get("exec_account"), "demo")  # هنوز عوض نشده
        t, _ = await press("smart_acc_real_confirm")
        self.assertIn("واقعی تنظیم شد", t)
        self.assertEqual(storage.get_user(cid).get("exec_account"), "real")
        self.assertFalse(self.bot._smart_cfg(cid).force_demo)



class ConnectWrapperTests(unittest.IsolatedAsyncioTestCase):
    """رگرسیون باگ «دمو/واقعی وصل نمی‌شود»: شنوندهٔ سیگنال نباید هندلر کتابخانه را بکشد."""

    async def test_signal_wrapper_delegates_to_library_handler(self):
        from pocket_client import PocketClient

        class FakeSio:
            def __init__(self):
                self.handlers = {"/": {}}

            def on(self, event, handler=None, namespace=None):
                ns = namespace or "/"
                self.handlers.setdefault(ns, {})[event] = handler  # assignment مثل socketio واقعی

        class FakeClient:
            def __init__(self):
                self.sio = FakeSio()
                self.calls = []

                async def handle_new_event(event_name, data=None):
                    self.calls.append(event_name)
                    return "handled"

                self.handle_new_event = handle_new_event
                self.sio.on("*", handler=self.handle_new_event)

        pc = PocketClient()
        fc = FakeClient()
        pc._install_signal_listener(fc)
        h = fc.sio.handlers["/"]["*"]
        r1 = await h("signal_update", {"asset": "EUR/HUF OTC", "direction": "sell", "duration": 60})
        r2 = await h("auth/success", {"balance": 100})
        self.assertEqual(fc.calls, ["signal_update", "auth/success"])  # هندلر اصلی هر دو را دید
        self.assertEqual((r1, r2), ("handled", "handled"))
        sigs = pc.pop_signals()
        self.assertEqual(len(sigs), 1)
        self.assertEqual(sigs[0]["direction"], "PUT")



class SignalSubscribeTests(unittest.IsolatedAsyncioTestCase):
    """رگرسیون باگ صفر سیگنال: باید signals/subscribe فرستاده شود؛ قالب واقعی camelCase پارس شود."""

    def test_real_copy_signal_shape_camelcase(self):
        from pocket_client import parse_signal_payloads
        payload = {"symbol": "EURUSD_otc", "action": "call", "expiredAt": 1893456000,
                   "amount": 10, "timeframe": 60, "signalId": "sig-1", "createdAt": 1893455700}
        got = parse_signal_payloads(payload)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["direction"], "CALL")
        self.assertEqual(got[0]["asset"], "EURUSD_otc")
        self.assertEqual(got[0]["expiry_ts"], 1893456000.0)
        self.assertEqual(got[0]["duration"], 60)
        self.assertEqual(got[0]["signal_id"], "sig-1")

    def test_nested_signals_list_and_own_deal_ignored(self):
        from pocket_client import parse_signal_payloads
        nested = {"data": {"signals": [{"asset": "EUR/HUF OTC", "direction": "sell", "duration": 60}]}}
        got = parse_signal_payloads(nested)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["direction"], "PUT")
        deal = {"asset": "EURUSD_otc", "command": 0, "openTime": "x", "closeTime": "y",
                "openPrice": 1.0, "closePrice": 1.1, "percentProfit": 80}
        self.assertEqual(parse_signal_payloads(deal), [])

    async def test_subscribe_sends_event_and_wrapper_counts(self):
        from pocket_client import PocketClient
        pc = PocketClient()
        sent = []

        class FakeClient:
            async def send(self, event, data=None):
                sent.append(event)

            async def handle_new_event(self, event_name=None, data=None):
                return "handled"

        class FakeSio:
            def __init__(self):
                self.handlers = {"/": {}}

            def on(self, event, handler=None, namespace=None):
                self.handlers.setdefault(namespace or "/", {})[event] = handler

        fc = FakeClient()
        fc.sio = FakeSio()
        fc.sio.on("*", handler=fc.handle_new_event)
        pc._client = fc
        pc.simulation = False
        self.assertTrue(await pc.subscribe_signals())
        self.assertEqual(sent, ["signals/subscribe"])
        self.assertTrue(pc.signals_subscribed)

        pc._install_signal_listener(fc)
        h = fc.sio.handlers["/"]["*"]
        import json as _json
        r = await h("signal", _json.dumps({"symbol": "GBPUSD_otc", "action": "put", "timeframe": 60, "expiredAt": 1893456000}))
        self.assertEqual(r, "handled")                      # هندلر اصلی کتابخانه هنوز صدا زده می‌شود
        sigs = pc.pop_signals()
        self.assertEqual(len(sigs), 1)                      # رشتهٔ JSON هم پارس شد
        self.assertEqual(sigs[0]["direction"], "PUT")
        self.assertEqual(pc.frame_event_counts.get("signal"), 1)
        self.assertTrue(any(d.startswith("signal:") for d in pc.recent_frame_descs))
        # فریم دیل خودمان سیگنال ساخته نمی‌شود
        await h("updateOpenedDeals", [{"asset": "EURUSD_otc", "command": 0, "openTime": "x",
                                       "closeTime": "y", "openPrice": 1.0, "closePrice": 1.1, "percentProfit": 80}])
        self.assertEqual(pc.pop_signals(), [])



class SignalFeedTests(unittest.IsolatedAsyncioTestCase):
    """فید واقعی سرور: signals/load و signals/update با قالب [[asset,[[tf,code]],price]]."""

    def test_parse_real_feed_sample(self):
        from pocket_client import parse_signal_feed, _decode_json_payload
        raw = b'{"signals":[["#PFE_otc",[[5,4]],24.9807],["EURGBP_otc",[[3,2]],0.84381],["#AAPL",[[1,0]],327.93]]}'
        rows = parse_signal_feed(_decode_json_payload(raw))
        self.assertEqual([(r["asset"], r["tf_min"], r["code"]) for r in rows],
                         [("PFE_otc", 5, 4), ("EURGBP_otc", 3, 2), ("AAPL", 1, 0)])
        self.assertEqual(rows[0]["price"], 24.9807)

    def test_load_seeds_state_update_transitions(self):
        from pocket_client import PocketClient, _decode_json_payload
        pc = PocketClient()
        pc._register_signal_feed(_decode_json_payload(
            b'{"signals":[["#AAPL_otc",[[1,4],[2,1]],327.93]]}'), "signals/load")
        queued = pc.pop_signal_transitions()
        self.assertEqual(len(queued), 2)
        self.assertTrue(all(t["initial"] for t in queued))          # لود اولیه وارد کپی نمی‌شود
        pc._register_signal_feed(_decode_json_payload(
            b'{"signals":[["#AAPL_otc",[[1,2]],328.10]]}'), "signals/update")
        queued = pc.pop_signal_transitions()
        self.assertEqual(len(queued), 1)
        self.assertEqual((queued[0]["code"], queued[0]["prev_code"], queued[0]["initial"]), (2, 4, False))
        pc._register_signal_feed(_decode_json_payload(
            b'{"signals":[["#AAPL_otc",[[1,2]],328.20]]}'), "signals/update")
        self.assertEqual(pc.pop_signal_transitions(), [])            # بدون تغییر کد = بدون transition


if __name__ == "__main__":
    unittest.main(verbosity=2)
