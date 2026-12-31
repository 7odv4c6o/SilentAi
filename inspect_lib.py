"""تست اتصال واقعی Pocket Option بدون ثبت ترید.
اجرا روی سرور:  pixi run -e python-dev python inspect_lib.py
SSID/UID سبک اتصال از bot.db خوانده می‌شود (همان‌هایی که در ربات وارد کردی).
خروجی مهم: نوع اتصال (sessionToken/session) | بالانس دمو/واقعی | ارزهای payout بالا | تعداد کندل واقعی
"""
import asyncio
import sqlite3

from pocket_client import PocketClient


def load_account():
    con = sqlite3.connect("bot.db")
    con.row_factory = sqlite3.Row
    try:
        row = con.execute(
            "SELECT * FROM users WHERE ssid != '' AND uid != 0 LIMIT 1"
        ).fetchone()
    except sqlite3.Error:
        row = None
    con.close()
    return row


async def main():
    row = load_account()
    if row is None:
        raise SystemExit("❌ هیچ اکانتی در bot.db نیست — اول از دکمه «اضافه کردن اکانت» فریم auth را در ربات بفرست")

    u = dict(row)
    ssid = u.get("ssid") or ""
    uid = u.get("uid") or 0
    dialect = u.get("auth_dialect") or "session"
    lang = u.get("auth_lang") or "en"
    auth_url = u.get("auth_url") or ""
    min_payout = int(u.get("min_payout", 90) or 0)

    print("chat_id:", u.get("chat_id"), "| uid:", uid, "| طول توکن:", len(ssid))
    print("نوع اتصال:", dialect, "| lang:", lang, "| currentUrl:", auth_url or "(پیش‌فرض)")
    print("فیلتر payout:", ("≥" + str(min_payout) + "%") if min_payout else "همه")

    print("\n--- خواندن بالانس دمو + واقعی (ترتیبی) ---")
    balances = await PocketClient.fetch_all_balances(
        ssid, uid, dialect=dialect, lang=lang, auth_url=auth_url, timeout=20)
    print("demo :", balances.get("demo"))
    print("real :", balances.get("real"))

    print("\n--- اسکن ارزهای payout بالا (حالت دمو، بدون ترید) ---")
    client = PocketClient(ssid, uid, True, assets=None,
                          dialect=dialect, lang=lang, auth_url=auth_url)
    ok = await client.connect(timeout=20)
    print("connect:", ok, "| simulation:", client.simulation, "| ready:", client._ready())
    if ok:
        universe, payouts = await client.get_scan_universe(min_payout=min_payout)
        print(f"ارزهای منتخب برای اسکن: {len(universe)}")
        print("مثال:", ", ".join(f"{a} (+{payouts.get(a, '?')}%)" for a in universe[:12]))
        results = await client.scan_assets(timeframe=60, count=60, min_confidence=62,
                                           min_payout=min_payout)
        print(f"ارز بررسی‌شده: {len(results)}")
        for r in results[:10]:
            print(f"{r['asset']}: سیگنال={r.get('signal')} اطمینان={r.get('confidence')}% "
                  f"payout={r.get('payout') or '-'}% کندل={r.get('candles')}")
    await client.disconnect()
    print("\n✅ تست تمام شد — هیچ تریدی ثبت نشد.")


if __name__ == "__main__":
    asyncio.run(main())
