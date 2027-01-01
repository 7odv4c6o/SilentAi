# -*- coding: utf-8 -*-
"""ثبت تیک‌های زندهٔ کندل‌ها برای بک‌تست واقعی و آموزش آیندهٔ ML.

منبع تیک: پولینگ کندل در حال تشکیل از API بروکر (هر پول یک اسنپ‌شات قیمت).
حجم واقعی از API در دسترس نیست و هیچ دادهٔ جعلی تولید نمی‌شود.
"""
import json
import os


class TickRecorder:
    def __init__(self, path):
        self.path = path
        self._buf = []

    def record(self, asset, ts, candle_open, open_price, high, low, price, payout=None):
        self._buf.append({
            "asset": asset, "ts": float(ts), "candle_open": int(candle_open),
            "open": float(open_price), "high": float(high), "low": float(low),
            "price": float(price), "payout": payout,
        })

    def flush(self):
        if not self._buf:
            return
        d = os.path.dirname(self.path)
        if d:
            os.makedirs(d, exist_ok=True)
        with open(self.path, "a", encoding="utf-8") as f:
            for r in self._buf:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        self._buf = []


def load_ticks(path):
    out = []
    if not path or not os.path.exists(path):
        return out
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except Exception:
                continue
            if isinstance(r, dict) and "ts" in r and "price" in r:
                out.append(r)
    out.sort(key=lambda r: (r.get("asset", ""), float(r.get("ts") or 0)))
    return out
