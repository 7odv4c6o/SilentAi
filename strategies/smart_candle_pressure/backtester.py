# -*- coding: utf-8 -*-
"""بک‌تست واقعی روی تیک‌های ثبت‌شده (Tick Replay).

از OHLC به‌تنهایی حرکت داخل کندل ساخته نمی‌شود؛ فقط دادهٔ تیک واقعیِ ذخیره‌شده
توسط TickRecorder استفاده می‌شود. اگر داده کافی نباشد، نتیجهٔ جعلی تولید
نمی‌شود و خطای صریح برمی‌گردد.
"""
import bisect
import math
import time
from collections import defaultdict

from .config import SmartCandleConfig
from .strategy import SmartCandlePressure
from .tick_recorder import load_ticks

ANALYSIS_SECONDS = (3, 5, 8, 10, 12, 15, 20, 25, 30)


def _ci95(p, n):
    if n <= 0:
        return (0.0, 0.0)
    se = math.sqrt(max(p * (1.0 - p), 0.0) / n)
    return (round(max(0.0, p - 1.96 * se), 4), round(min(1.0, p + 1.96 * se), 4))


def _report(trades, skipped_n):
    n = len(trades)
    wins = sum(1 for t in trades if t["result"] == "win")
    losses = sum(1 for t in trades if t["result"] == "loss")
    draws = sum(1 for t in trades if t["result"] == "draw")
    winrate = (wins / n) if n else 0.0
    ev = (sum(t["profit"] for t in trades) / n) if n else 0.0
    cum = peak = mdd = 0.0
    consec = max_consec = 0
    for t in trades:
        cum += t["profit"]
        peak = max(peak, cum)
        mdd = max(mdd, peak - cum)
        if t["result"] == "loss":
            consec += 1
            max_consec = max(max_consec, consec)
        elif t["result"] == "win":
            consec = 0

    def group(keyfn):
        g = defaultdict(list)
        for t in trades:
            g[str(keyfn(t))].append(t)
        return {k: {"trades": len(v), "winrate": round(sum(1 for x in v if x["result"] == "win") / len(v), 4),
                    "ev": round(sum(x["profit"] for x in v) / len(v), 4),
                    "net_units": round(sum(x["profit"] for x in v), 2)} for k, v in sorted(g.items())}

    by_asset = group(lambda t: t["asset"])
    best_asset = None
    worst_asset = None
    rated = [(k, v) for k, v in by_asset.items() if v["trades"] >= 3]
    if rated:
        best_asset = max(rated, key=lambda kv: kv[1]["ev"])[0]
        worst_asset = min(rated, key=lambda kv: kv[1]["ev"])[0]

    cut = int(n * 0.7)
    ins, oos = trades[:cut], trades[cut:]

    def _mini(ts):
        if not ts:
            return {"trades": 0, "winrate": 0.0, "ev": 0.0}
        return {"trades": len(ts),
                "winrate": round(sum(1 for x in ts if x["result"] == "win") / len(ts), 4),
                "ev": round(sum(x["profit"] for x in ts) / len(ts), 4)}

    return {
        "total_trades": n, "wins": wins, "losses": losses, "draws": draws,
        "winrate": round(winrate, 4), "loss_rate": round(losses / n, 4) if n else 0.0,
        "draw_rate": round(draws / n, 4) if n else 0.0,
        "net_profit_units": round(sum(t["profit"] for t in trades), 2),
        "expected_value": round(ev, 4),
        "max_drawdown_units": round(mdd, 2),
        "max_consecutive_losses": max_consec,
        "avg_entry_second": round(sum(t["entry_second"] for t in trades) / n, 2) if n else 0.0,
        "avg_expiration_sec": round(sum(t["duration"] for t in trades) / n, 1) if n else 0.0,
        "skipped": int(skipped_n),
        "best_asset": best_asset, "worst_asset": worst_asset,
        "by_asset": by_asset,
        "by_hour": group(lambda t: t["hour"]),
        "by_market_type": group(lambda t: t["market_type"]),
        "by_entry_second": group(lambda t: t["entry_second"]),
        "by_expiration": group(lambda t: t["duration"]),
        "in_sample": _mini(ins), "out_of_sample": _mini(oos),
        "winrate_ci95": _ci95(winrate, n),
    }


class TickBacktester:
    def __init__(self, cfg=None, predictor=None):
        self.cfg = cfg or SmartCandleConfig()
        self.predictor = predictor
        self.strategy = SmartCandlePressure(self.cfg)

    def run(self, ticks=None, path=None, analysis_seconds=ANALYSIS_SECONDS, predictor=None):
        if ticks is None and path:
            ticks = load_ticks(path)
        ticks = ticks or []
        if len(ticks) < 50:
            return {"ok": False,
                    "error": "دادهٔ تیک کافی ثبت نشده است؛ ابتدا تحلیل زندهٔ Smart را مدتی اجرا کن تا تیک واقعی ذخیره شود (نتیجهٔ جعلی ساخته نمی‌شود)."}
        groups = {}
        for r in ticks:
            try:
                key = (str(r["asset"]), int(r["candle_open"]))
            except Exception:
                continue
            groups.setdefault(key, []).append(r)
        for g in groups.values():
            g.sort(key=lambda x: float(x["ts"]))
        keys = sorted(groups.keys(), key=lambda k: (k[1], k[0]))
        if len(keys) < 5:
            return {"ok": False,
                    "error": f"کندل کامل کافی نیست ({len(keys)} کندل)؛ حداقل ۵ کندل ثبت‌شده لازم است."}

        summaries = {}
        per_asset = defaultdict(list)   # asset -> [(open_time, summary)]
        for key in keys:
            g = groups[key]
            s = {"time": key[1], "open": float(g[0]["open"]),
                 "high": max(float(x["high"]) for x in g),
                 "low": min(float(x["low"]) for x in g),
                 "close": float(g[-1]["price"])}
            summaries[key] = s
            per_asset[key[0]].append((key[1], s))
        for lst in per_asset.values():
            lst.sort(key=lambda x: x[0])

        cfg = SmartCandleConfig.from_dict(self.cfg.to_dict())
        _pred = predictor if predictor is not None else self.predictor
        if _pred is None:
            # بدون مدل احتمالی معتبر، بازپخش روی رفتار قانونی V1 انجام می‌شود
            # (پروفایل ثابت + انقضای سر کندل) تا مقایسهٔ قبل/بعد منصفانه بماند.
            cfg.ai_auto_analysis = False
            cfg.ai_auto_entry = False
            cfg.ai_auto_expiration = False
            cfg.expiry_mode = "same_candle"
        strategy = SmartCandlePressure(cfg)
        results = {int(s): [] for s in analysis_seconds}
        skipped = {int(s): 0 for s in analysis_seconds}

        for key in keys:
            asset, c_open = key
            g = groups[key]
            lst = per_asset[asset]
            times = [x[0] for x in lst]
            idx = bisect.bisect_left(times, c_open)
            closed_hist = [s for _t, s in lst[max(0, idx - 134):idx]]
            open_price = float(g[0]["open"])
            final_price = float(g[-1]["price"])
            hour = time.localtime(c_open).tm_hour
            mtype = "OTC" if str(asset).endswith("_otc") else "Regular"
            for sec in analysis_seconds:
                sec = int(sec)
                target_ts = c_open + sec
                upto = [r for r in g if float(r["ts"]) <= target_ts + 1e-9]
                if len(upto) < 3:
                    skipped[sec] += 1
                    continue
                last = upto[-1]
                tick_hist = [{"ts": float(r["ts"]), "price": float(r["price"])}
                             for r in g if c_open <= float(r["ts"]) <= float(last["ts"])]
                dec = strategy.decide(
                    asset=asset, candle_open_time=c_open, timeframe_sec=60,
                    open_price=open_price,
                    high=max(float(r["high"]) for r in upto),
                    low=min(float(r["low"]) for r in upto),
                    current_price=float(last["price"]), ticks=tick_hist,
                    closed_candles=closed_hist, payout_pct=last.get("payout"),
                    m5_dir=None, m15_dir=None, now_ts=float(last["ts"]),
                    predictor=_pred)
                if dec.action == "NO_TRADE":
                    skipped[sec] += 1
                    continue
                entry_rec = next((r for r in g if float(r["ts"]) >= target_ts + float(cfg.execution_delay_sec or 0.0)), last)
                entry_price = float(entry_rec["price"])
                if dec.duration is not None and int(dec.duration) != 60 - sec - int(cfg.execution_delay_sec or 0) and cfg.expiry_mode not in ("same_candle", "fixed"):
                    out_rec = next((r for r in g if float(r["ts"]) >= float(entry_rec["ts"]) + float(dec.duration)), None)
                    if out_rec is None:
                        skipped[sec] += 1
                        continue
                    outcome_price = float(out_rec["price"])
                    duration = int(dec.duration)
                elif cfg.expiry_mode == "fixed":
                    out_rec = next((r for r in g if float(r["ts"]) >= float(entry_rec["ts"]) + float(cfg.expiry_fixed_sec or 60)), None)
                    if out_rec is None:
                        skipped[sec] += 1
                        continue
                    outcome_price = float(out_rec["price"])
                    duration = int(cfg.expiry_fixed_sec or 60)
                else:
                    outcome_price = final_price
                    duration = int(dec.duration or 60)
                payout_ratio = float(last.get("payout") or cfg.min_payout or 80) / 100.0
                if dec.action == "CALL":
                    result = "win" if outcome_price > entry_price else ("draw" if outcome_price == entry_price else "loss")
                else:
                    result = "win" if outcome_price < entry_price else ("draw" if outcome_price == entry_price else "loss")
                profit = payout_ratio if result == "win" else (-1.0 if result == "loss" else 0.0)
                results[sec].append({
                    "asset": asset, "candle_open": c_open, "hour": hour,
                    "market_type": mtype, "direction": dec.action,
                    "entry_second": sec, "duration": duration,
                    "entry_price": entry_price, "outcome_price": outcome_price,
                    "result": result, "profit": round(profit, 4),
                    "score": dec.score,
                })

        return {
            "ok": True,
            "total_ticks": len(ticks),
            "total_candles": len(keys),
            "generated_from": "real recorded ticks (tick replay)",
            "by_analysis_second": {
                str(sec): {"report": _report(results[sec], skipped[sec]), "skipped": skipped[sec]}
                for sec in analysis_seconds
            },
        }
