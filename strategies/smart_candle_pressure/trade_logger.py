# -*- coding: utf-8 -*-
"""لاگ تصمیم‌ها (JSONL) و قالب‌بندی پیام تلگرام سیگنال Smart."""
import json
import os


class DecisionLogger:
    def __init__(self, path):
        self.path = path
        self._seen = set()

    def log(self, record, force=False):
        """NO_TRADE فقط یک‌بار برای هر نماد/کندل؛ تصمیم‌های واقعی همیشه ثبت می‌شوند."""
        key = (record.get("asset"), record.get("candle_open"))
        if not force and key in self._seen:
            return False
        self._seen.add(key)
        d = os.path.dirname(self.path)
        if d:
            os.makedirs(d, exist_ok=True)
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
        return True


def format_smart_signal(*, asset, display, direction, score, buy_p, sell_p,
                        pressure_source, amount, duration, entry_price,
                        entry_text, expiry_text, elapsed=0.0, account_label="🟢 دمو",
                        reasons=None, result_block=None):
    arrow = "🟢" if direction == "CALL" else "🔴"
    src_fa = "حجم واقعی" if pressure_source == "real" else "تخمینی از روی تیک‌های قیمت"
    lines = [
        "🔥 SMART CANDLE PRESSURE V1",
        "━━━━━━━━━━━━━━━━",
        f"💱 نماد: {display} ({asset})",
        f"{arrow} جهت: {direction}",
        f"🎯 امتیاز: {int(score or 0)}/100",
        f"📊 فشار خرید: {float(buy_p or 0):.1f}% | فشار فروش: {float(sell_p or 0):.1f}% ({src_fa})",
        f"⏱ زمان ورود: {entry_text} | ⏳ انقضا: {expiry_text} ({int(duration or 0)} ثانیه)",
        f"💲 مبلغ: {float(amount or 0):.2f}$ | قیمت ورود: {entry_price}",
        f"💳 حساب اجرا: {account_label}",
    ]
    if reasons:
        lines.append("📝 نکات کلیدی:")
        for r in list(reasons)[:5]:
            lines.append(f"• {r}")
    if result_block:
        lines.append("━━━━━━━━━━━━━━━━")
        lines.append(result_block)
    return "\n".join(lines)
