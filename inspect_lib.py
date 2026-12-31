"""تست اتصال واقعی Pocket Option بدون ثبت ترید.
اجرا روی سرور:  python3 inspect_lib.py
SSID و UID از bot.db خوانده می‌شود (همان‌هایی که در ربات وارد کردی).
خروجی مهم: authorized | بالانس دمو/واقعی | تعداد کندل واقعی هر ارز
"""
import asyncio
import sqlite3

from analysis import analyze
from pocket_client import DEFAULT_ASSETS, PocketClient


def load_account():
    con = sqlite3.connect("bot.db")
    con.row_factory = sqlite3.Row
    row = con.execute(
        "SELECT chat_id, ssid, uid, is_demo FROM users WHERE ssid != '' AND uid != 0 LIMIT 1"
    ).fetchone()
    con.close()
    return row


async def main():
    row = load_account()
    if row is None:
        raise SystemExit("❌ هیچ اکانتی در bot.db نیست — اول SSID و UID را در ربات وارد کن")

    print("chat_id:", row["chat_id"], "| uid:", row["uid"], "| طول SSID:", len(row["ssid"] or ""))

    print("\n--- خواندن بالانس دمو + واقعی ---")
    balances = await PocketClient.fetch_all_balances(row["ssid"], row["uid"])
    print("demo :", balances.get("demo"))
    print("real :", balances.get("real"))

    print("\n--- تست کندل واقعی (حالت دمو، بدون ترید) ---")
    client = PocketClient(row["ssid"], row["uid"], True, assets=DEFAULT_ASSETS)
    ok = await client.connect()
    print("connect:", ok, "| simulation:", client.simulation, "| ready:", client._ready())
    if ok and not client.simulation:
        for asset in DEFAULT_ASSETS:
            candles = await client.get_candles(asset, 60, 60)
            sig = analyze(candles) if candles else {"signal": None, "confidence": 0}
            print(f"{asset}: {len(candles)} کندل واقعی | سیگنال={sig.get('signal')} اطمینان={sig.get('confidence')}%")
    await client.disconnect()
    print("\n✅ تست تمام شد — هیچ تریدی ثبت نشد.")


if __name__ == "__main__":
    asyncio.run(main())
