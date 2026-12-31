"""تست‌های Silent Sniper V1 — فقط با داده مصنوعی کنترل‌شده (برای تست منطق، نه سیگنال زنده)."""
import asyncio
import math
import os
import tempfile
import types
import unittest

os.environ.setdefault("TELEGRAM_BOT_TOKEN", "1:test")

import silent_sniper as ss
import storage

T0 = 1700000040  # هم‌تراز دقیقه


def htf_series(tf, count=300, end_offset=0):
    """روند صعودی M5/M15 با کندل‌های تأییدشده (HH/HL و ADX بالا)."""
    out = []
    start_t = T0 + end_offset - (count - 1) * tf
    for i in range(count):
        c = 100 + 0.09 * i + 1.5 * math.sin(i / 14 * 2 * math.pi)
        o = c - 0.05
        out.append({"time": start_t + i * tf, "open": o,
                    "high": max(o, c) + 0.06, "low": min(o, c) - 0.06, "close": c})
    return out


def make_m1_setup1(wick=0.0004):
    """زیگ‌زاگ صعودی + پولبک به کف بالاتر + Liquidity Sweep + Bullish Engulfing در کندل آخر."""
    anchors = [(0, 1.1000), (6, 1.1032), (12, 1.1012), (18, 1.1052), (24, 1.1027),
               (30, 1.1072), (36, 1.1047), (42, 1.1092), (48, 1.1067), (54, 1.1112),
               (60, 1.1082), (66, 1.1132), (72, 1.1102), (78, 1.1127), (84, 1.1167), (90, 1.1112)]
    closes = []
    for (i0, p0), (i1, p1) in zip(anchors, anchors[1:]):
        for i in range(i0, i1):
            closes.append(p0 + (p1 - p0) * (i - i0) / (i1 - i0))
    closes.append(anchors[-1][1])
    cs = []
    for i, c in enumerate(closes):
        o = cs[-1]["close"] if cs else c - 0.0003
        cs.append({"time": T0 + i * 60, "open": o, "high": max(o, c) + wick,
                   "low": min(o, c) - wick, "close": c})
    for idx in (6, 18, 30, 42, 54, 66, 84):
        cs[idx]["high"] += 0.00012
    for idx in (12, 24, 36, 48, 60, 72, 90):
        cs[idx]["low"] -= 0.00012
    ref = cs[90]["low"]
    cs.append({"time": T0 + 91 * 60, "open": cs[90]["close"], "high": ref + 0.00145,
               "low": ref + 0.00018, "close": ref + 0.00115})
    cs.append({"time": T0 + 92 * 60, "open": ref + 0.00032, "high": ref + 0.00048,
               "low": ref + 0.00010, "close": ref + 0.00020})
    cs.append({"time": T0 + 93 * 60, "open": ref + 0.00019, "high": ref + 0.00052,
               "low": ref - 0.00018, "close": ref + 0.00037})
    return cs


def make_m1_setup2():
    """ایمپالس قدرتمند + ۳ کندل فشردگی بالای میانی + بریک‌اوت صعودی."""
    cs = []
    for i in range(80):
        c = 1.1000 + 0.00013 * i + 0.0008 * math.sin(i / 7 * 2 * math.pi)
        o = cs[-1]["close"] if cs else c - 0.0002
        cs.append({"time": T0 + i * 60, "open": o, "high": max(o, c) + 0.00025,
                   "low": min(o, c) - 0.00025, "close": c})
    atr = ss.atr_series(cs)[-1]
    pod = cs[-1]["close"] + 0.0001
    cs.append({"time": T0 + len(cs) * 60, "open": pod + 0.0003, "high": pod + 0.00042,
               "low": pod - 0.00012, "close": pod})
    R = 1.4 * atr
    io, ic = pod, pod + 0.85 * R
    cs.append({"time": T0 + len(cs) * 60, "open": io, "high": ic + 0.05 * R, "low": io, "close": ic})
    hi_bound = io + R
    for lo, hi in [(hi_bound - 0.30 * R, hi_bound - 0.10 * R),
                   (hi_bound - 0.22 * R, hi_bound - 0.02 * R),
                   (hi_bound - 0.28 * R, hi_bound - 0.08 * R)]:
        cs.append({"time": T0 + len(cs) * 60, "open": hi - 0.4 * (hi - lo), "high": hi,
                   "low": lo, "close": hi - 0.55 * (hi - lo)})
    range_hi = max(c["high"] for c in cs[-3:])
    cs.append({"time": T0 + len(cs) * 60, "open": range_hi - 0.1 * R,
               "high": range_hi + 0.18 * R, "low": range_hi - 0.12 * R,
               "close": range_hi + 0.12 * R})
    return cs


class IndicatorTests(unittest.TestCase):
    def test_ema_rsi_atr_adx(self):
        vals = [float(i) for i in range(1, 80)]
        self.assertAlmostEqual(ss.ema_series(vals, 20)[-1], 69.5, places=6)  # SMA20 سپس بازگشتی
        closes = [100 + i * 0.5 for i in range(60)]
        self.assertEqual(ss.rsi_series(closes)[-1], 100.0)  # بدون ضرر
        cs = htf_series(900)
        self.assertGreater(ss.atr_series(cs)[-1], 0)
        self.assertGreater(ss.adx_series(cs)[-1], 20)

    def test_swing_no_repaint(self):
        cs = []
        prices = [10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 19, 18, 17]
        for i, p in enumerate(prices):
            cs.append({"time": T0 + i * 60, "open": p, "high": p + 0.1, "low": p - 0.1, "close": p})
        # در برش تا کندل ۱۱ (یک کندل بعد از سقف)، پیوت ۱۰ نباید ظاهر شود
        self.assertFalse(any(s["index"] == 10 for s in ss.find_swings(cs[:12])))
        # بعد از دو کندل بعد از سقف، پیوت تأیید می‌شود
        self.assertTrue(any(s["index"] == 10 and s["type"] == "high" for s in ss.find_swings(cs[:13])))

    def test_patterns(self):
        pin = {"open": 10.2, "high": 10.35, "low": 9.0, "close": 10.3}
        self.assertTrue(ss.bullish_pin(pin))
        prev = {"open": 10.5, "high": 10.6, "low": 9.9, "close": 10.0}
        cur = {"open": 9.95, "high": 10.7, "low": 9.9, "close": 10.6}
        self.assertTrue(ss.bullish_engulfing(prev, cur))
        self.assertFalse(ss.bullish_engulfing(cur, prev))
        self.assertTrue(ss._is_u_shape([10, 10, 8, 10, 10], 1))
        self.assertFalse(ss._is_u_shape([10, 10.2, 10.1, 10.3], 1))

    def test_trend_and_conflict(self):
        m15 = htf_series(900)
        m5 = htf_series(300)
        self.assertEqual(ss.trend_for(m15, "M15")["direction"], "CALL")
        # آینه کامل سری صعودی حول ۳۰۰: open/high/low/close همگی معکوس می‌شوند
        bear = [dict(c, open=300 - c["open"], close=300 - c["close"],
                     high=300 - c["low"], low=300 - c["high"]) for c in m15]
        self.assertEqual(ss.trend_for(bear, "M15")["direction"], "PUT")
        r = ss.analyze_sniper(make_m1_setup1(), m5, bear, payout=92)
        self.assertFalse(r["eligible"])  # تعارض روند => ممنوع


class SetupTests(unittest.TestCase):
    def test_setup1_eligible(self):
        r = ss.analyze_setup1(make_m1_setup1(), htf_series(300), htf_series(900), payout=92)
        self.assertTrue(r["eligible"], r["rejections"])
        self.assertEqual(r["direction"], "CALL")
        self.assertGreaterEqual(r["score"], 90)
        self.assertIn("Liquidity Sweep", r["checks_passed"])

    def test_setup1_rejections(self):
        m1 = make_m1_setup1()
        r = ss.analyze_setup1(m1, htf_series(300), htf_series(900), payout=70)
        self.assertFalse(r["eligible"])
        self.assertTrue(any("Payout" in x for x in r["rejections"]))
        r2 = ss.analyze_setup1(m1[:40], htf_series(300), htf_series(900), payout=92)
        self.assertFalse(r2["eligible"])  # داده ناکافی

    def test_setup2_eligible_and_u_shape(self):
        m5, m15 = htf_series(300), htf_series(900)
        r = ss.analyze_setup2(make_m1_setup2(), m5, m15, payout=92)
        self.assertTrue(r["eligible"], r["rejections"])
        self.assertEqual(r["setup"], "sniper2")


class BacktestReportTests(unittest.TestCase):
    def test_report_metrics(self):
        trades = [
            {"result": "win", "profit": 9.2, "amount": 10, "entry_time": T0, "hour_tehran": 10, "asset": "A", "setup": "sniper1"},
            {"result": "loss", "profit": -10, "amount": 10, "entry_time": T0 + 3600, "hour_tehran": 11, "asset": "A", "setup": "sniper1"},
            {"result": "win", "profit": 9.2, "amount": 10, "entry_time": T0 + 7200, "hour_tehran": 10, "asset": "B", "setup": "sniper2"},
            {"result": "draw", "profit": 0, "amount": 10, "entry_time": T0 + 10800, "hour_tehran": 12, "asset": "B", "setup": "sniper2"},
        ]
        rep = ss.performance_report(trades, 1000)
        self.assertEqual((rep["wins"], rep["losses"], rep["draws"]), (2, 1, 1))
        self.assertAlmostEqual(rep["net_profit"], 8.4)
        self.assertAlmostEqual(rep["winrate"], 66.67, places=2)
        self.assertEqual(rep["max_losing_streak"], 1)
        self.assertEqual(rep["sample_status"], "insufficient")
        self.assertIn("train", rep["splits"])

    def test_backtest_runs_without_lookahead(self):
        # ۱۷۰ کندل روند صعودی ابتدایی + ستاپ در انتها (تحلیل به حداقل ~۲۵۰ کندل نیاز دارد)
        lead = []
        for i in range(170):
            c = 1.0900 + 0.00012 * i + 0.0006 * math.sin(i / 9 * 2 * math.pi)
            o = lead[-1]["close"] if lead else c - 0.0002
            lead.append({"time": T0 + i * 60, "open": o, "high": max(o, c) + 0.00025,
                         "low": min(o, c) - 0.00025, "close": c})
        setup = make_m1_setup1()
        shift = 170 * 60
        setup = [dict(c, time=c["time"] + shift) for c in setup]
        m1 = lead + setup
        last_t = m1[-1]["time"]
        entry_open = m1[-1]["close"] + 0.0001
        m1 = m1 + [{"time": last_t + 60, "open": entry_open, "high": entry_open + 0.001,
                    "low": entry_open - 0.0002, "close": entry_open + 0.0006},
                   {"time": last_t + 120, "open": entry_open + 0.0006, "high": entry_open + 0.001,
                    "low": entry_open + 0.0003, "close": entry_open + 0.0005}]
        m5 = htf_series(300, count=300, end_offset=-60)
        m15 = htf_series(900, count=300, end_offset=30)
        trades, meta = ss.backtest_asset("EURUSD_otc", m1, m5, m15, 92)
        self.assertGreaterEqual(len(trades), 1, trades)
        for t in trades:
            idx = int((t["entry_time"] - m1[0]["time"]) // 60)
            self.assertEqual(t["entry_price"], m1[idx]["open"])
            self.assertEqual(t["exit_price"], m1[idx]["close"])


class StorageAndBotTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        storage.DB_PATH = os.path.join(self.tmp.name, "test.db")
        storage.init_db()
        import bot
        self.bot = bot
        self.chat = 424242

    async def asyncTearDown(self):
        self.tmp.cleanup()

    def test_paper_trade_storage_flow(self):
        cid = self.chat
        tid = storage.add_paper_trade(cid, "EURUSD_otc", "CALL", "sniper1", 95, 10.0, 92,
                                      1.1100, T0, T0 + 60, "OTC", "k1", ["Liquidity Sweep"])
        self.assertIsNotNone(tid)
        self.assertIsNone(storage.add_paper_trade(cid, "EURUSD_otc", "CALL", "sniper1", 95, 10.0, 92,
                                                  1.1100, T0, T0 + 60, "OTC", "k1", []))  # تکراری
        self.assertIsNone(storage.add_paper_trade(cid, "GBPUSD_otc", "PUT", "sniper2", 91, 10.0, 92,
                                                  1.2000, T0 + 60, T0 + 120, "OTC", "k2", []))  # باز است
        storage.close_paper_trade(tid, "win", 9.2, 1.1110, T0 + 60)
        self.assertAlmostEqual(storage.paper_balance(cid), 1009.2)
        storage.set_paper_balance_target(cid, 1000.0)
        self.assertAlmostEqual(storage.paper_balance(cid), 1000.0)

    async def test_open_and_close_message_flow(self):
        bot = self.bot
        cid = self.chat

        class FakeBot:
            def __init__(self): self.sent = []; self.edited = []
            async def send_message(self, chat_id, text, reply_markup=None):
                self.sent.append((chat_id, text, reply_markup))
                return types.SimpleNamespace(message_id=777)
            async def edit_message_text(self, text, chat_id=None, message_id=None, reply_markup=None):
                self.edited.append((text, chat_id, message_id))

        import sqlite3 as _sq
        import time as _time
        state = {}

        class FakeClient:
            simulation = False
            async def get_candles(self, asset, tf=60, count=60, min_count=None, wait_seconds=8):
                et = state.get("entry_time")
                base = state.get("entry_open", 1.11)
                entry_closed = {"time": et, "open": base,
                                "high": base + 0.001, "low": base - 0.0001,
                                "close": base + 0.0006}
                forming = {"time": et + 60, "open": entry_closed["close"],
                           "high": entry_closed["close"] + 0.0005, "low": entry_closed["close"],
                           "close": entry_closed["close"] + 0.0002}
                return [entry_closed, forming]

        m1 = make_m1_setup1()
        _shift = (int(_time.time()) // 60 * 60) - m1[-1]["time"]
        m1 = [dict(c, time=c["time"] + _shift) for c in m1]
        m5, m15 = htf_series(300), htf_series(900)
        res = ss.analyze_setup1(m1, m5, m15, payout=92)
        self.assertTrue(res["eligible"], res["rejections"])
        scan = {"asset": "EURUSD_otc", "payout": 92, "is_otc": True, "market_type": "OTC",
                "analysis": res,
                "entry_candle": {"time": int(_time.time()), "open": m1[-1]["close"],
                                 "high": m1[-1]["close"] + 0.001, "low": m1[-1]["close"] - 0.0001,
                                 "close": m1[-1]["close"] + 0.0006},
                "closed_last": m1[-1]}
        # تأخیر ورود در تست با زمان واقعی قابل اعمال نیست؛ entry_ts مصنوعی قدیمی است و delay=None می‌شود
        app = types.SimpleNamespace(bot=FakeBot())
        u = storage.get_user(cid)
        tid = await bot._open_paper_trade(app, cid, u, scan)
        self.assertIsNotNone(tid)
        self.assertEqual(len(app.bot.sent), 1)
        self.assertIn("SILENT SNIPER V1", app.bot.sent[0][1])
        self.assertIn("CALL", app.bot.sent[0][1])
        self.assertIsNotNone(app.bot.sent[0][2].inline_keyboard[0][0].url)  # دکمه لینک بازار
        _op = storage.get_open_paper_trade(cid)
        state["entry_time"] = int(float(_op["entry_time"]))
        state["entry_open"] = float(_op["entry_price"])
        _conn = _sq.connect(storage.DB_PATH)  # در تست، انقضا را گذشته می‌کنیم تا بسته شود
        _conn.execute("UPDATE paper_trades SET expiry_time = entry_time - 1 WHERE id = ?", (tid,))
        _conn.commit(); _conn.close()
        await bot._close_due_paper_trades(FakeClient(), cid, app)
        self.assertEqual(len(app.bot.edited), 1)
        self.assertIn("WIN", app.bot.edited[0][0])
        self.assertGreater(storage.paper_balance(cid), 1000.0)

    async def test_sniper_panel_callbacks(self):
        bot = self.bot
        cid = self.chat

        class Q:
            def __init__(self): self.message = types.SimpleNamespace(chat_id=cid, message_id=42); self.data = ""; self.edits = []
            async def answer(self, *a, **k): pass
            async def edit_message_text(self, text, reply_markup=None, **k): self.edits.append(text)

        class FakeApp: pass
        async def press(data):
            q = Q(); q.data = data
            upd = types.SimpleNamespace(callback_query=q)
            ctx = types.SimpleNamespace(application=FakeApp(), user_data={})
            await bot.on_button(upd, ctx)
            return q.edits[-1] if q.edits else ""

        self.assertIn("SILENT SNIPER", await press("sniper_panel"))
        self.assertIn("تنظیمات استراتژی", await press("sniper_settings"))
        await press("sniper_setup2")
        self.assertEqual(storage.get_user(cid)["sniper_setup2"], 0)
        await press("sniper_pay85")
        self.assertEqual(storage.get_user(cid)["min_payout"], 85)
        self.assertIn("موجودی آزمایشی", await press("sniper_balance"))
        await press("sniper_setbal_1000")
        self.assertAlmostEqual(storage.paper_balance(cid), 1000.0)
        self.assertIn("آمار", await press("sniper_stats"))
        self.assertIn("فریم", await press("sniper_start"))  # بدون فریم شروع نمی‌شود
        self.assertEqual(storage.get_user(cid)["sniper_enabled"], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
