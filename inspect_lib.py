"""تست اتصال واقعی Pocket Option بدون ثبت ترید.
اجرا روی سرور:  pixi run -e python-dev python inspect_lib.py
فریم‌های دمو و واقعی از bot.db خوانده می‌شوند (همان‌هایی که در ربات فرستادی).
خروجی مهم: اسلات دمو/واقعی | بالانس هر دو | سرور واقعی پیدا‌شده | ارزهای payout بالا | کندل واقعی
"""
import asyncio
import sqlite3

import storage
from pocket_client import PocketClient


def load_account():
    con = sqlite3.connect("bot.db")
    con.row_factory = sqlite3.Row
    try:
        row = con.execute("SELECT * FROM users WHERE uid != 0 LIMIT 1").fetchone()
    except sqlite3.Error:
        row = None
    con.close()
    return row


def creds(u, prefix):
    return {"ssid": u.get(f"{prefix}_ssid") or "",
            "dialect": u.get(f"{prefix}_dialect") or "session",
            "lang": u.get(f"{prefix}_lang") or "en",
            "auth_url": u.get(f"{prefix}_url") or ""}


async def main():
    row = load_account()
    if row is None:
        raise SystemExit("❌ هیچ اکانتی در bot.db نیست — اول از دکمه «اضافه کردن اکانت» فریم‌ها را در ربات بفرست")

    u = dict(row)
    chat_id = u.get("chat_id")
    uid = u.get("uid") or 0
    demo_c = creds(u, "demo")
    real_c = creds(u, "real")
    real_c["region_url"] = u.get("real_region") or ""
    min_payout = int(u.get("min_payout", 90) or 0)

    print("chat_id:", chat_id, "| uid:", uid)
    for label, c in (("demo", demo_c), ("real", real_c)):
        print(f"{label}: موجود={bool(c['ssid'])} طول توکن={len(c['ssid'])} "
              f"dialect={c['dialect']} lang={c['lang']} url={c['auth_url'] or '(پیش‌فرض)'}")
    print("سرور واقعی کش‌شده:", real_c["region_url"] or "(هنوز پیدا نشده — پروب می‌شود)")
    print("فیلتر payout:", ("≥" + str(min_payout) + "%") if min_payout else "همه")

    print("\n--- خواندن بالانس دمو + واقعی (هرکدام با فریم خودش، ترتیبی) ---")
    balances = await PocketClient.fetch_all_balances(
        uid=uid, demo_creds=demo_c, real_creds=real_c, timeout=15, real_timeout=35)
    print("demo :", balances.get("demo"))
    print("real :", balances.get("real"))
    print("real_region پیدا‌شده:", balances.get("_real_region") or "-")
    if balances.get("_real_region"):
        try:
            storage.update_user(chat_id, real_region=balances["_real_region"])
            print("real_region در دیتابیس ذخیره شد ✅")
        except Exception as e:
            print("ذخیره region ناموفق:", e)

    # اسکن با اسلات دمو (اگر نیست، واقعی)
    scan_demo = bool(demo_c["ssid"])
    scan_c = demo_c if scan_demo else real_c
    print(f"\n--- اسکن ارزهای payout بالا (حالت {'دمو' if scan_demo else 'واقعی (دمو وارد نشده)'})، بدون ترید ---")
    client = PocketClient(scan_c["ssid"], uid, scan_demo, assets=None,
                          dialect=scan_c["dialect"], lang=scan_c["lang"],
                          auth_url=scan_c["auth_url"],
                          region_url=real_c["region_url"] if not scan_demo else "")
    ok = await client.connect(timeout=30 if not scan_demo else 20)
    print("connect:", ok, "| simulation:", client.simulation, "| ready:", client._ready(),
          "| region:", client.connected_region or "-")
    if ok and not scan_demo and client.connected_region:
        try:
            storage.update_user(chat_id, real_region=client.connected_region)
        except Exception:
            pass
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
