"""تست سریع موتور تحلیل — اجرا: python test_analysis.py"""
from analysis import analyze, simulate_candles

for asset in ["EURUSD_otc", "GBPUSD_otc", "USDJPY_otc"]:
    candles = simulate_candles(asset, 60)
    r = analyze(candles)
    print(asset, "->", r["signal"], f"{r['confidence']}%", r["indicators"])
    for reason in r["reasons"]:
        print("   -", reason)

# تست کندل ناکافی
assert analyze([])["signal"] is None
assert analyze(simulate_candles("X", 10))["signal"] is None
print("\n✅ تست‌ها پاس شدند")
