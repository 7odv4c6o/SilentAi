"""بررسی کتابخانه Pocket Option — چه متد/صفتی برای بالانس دارد.
اجرا:  python3 inspect_lib.py
SSID و UID از bot.db خوانده می‌شود (همان‌هایی که در ربات وارد کردی).
"""
import asyncio
import sqlite3

from pocket_client import PocketClient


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

    print("chat_id:", row["chat_id"], "| uid:", row["uid"], "| is_demo:", row["is_demo"])
    print("طول SSID:", len(row["ssid"] or ""))

    c = PocketClient(row["ssid"], row["uid"], bool(row["is_demo"]))
    ok = await c.connect()
    print("connect() ->", ok, "| simulation:", c.simulation)
    cl = c._client
    if cl is None:
        raise SystemExit("اتصال برقرار نشد — _client خالی است")

    print("\nنوع کلاینت:", type(cl).__module__ + "." + type(cl).__name__)

    bal_attrs = [a for a in dir(cl) if "bal" in a.lower()]
    print("صفت‌های مرتبط با بالانس:", bal_attrs)
    for a in bal_attrs:
        try:
            print(f"  {a} =", repr(getattr(cl, a)))
        except Exception as e:
            print(f"  {a} = <خطا: {e}>")

    print("\n--- نتیجه‌ی get_balance ما ---")
    print(await c.get_balance())

    print("\n--- متدهای عمومی کلاینت (برای عیب‌یابی) ---")
    print([a for a in dir(cl) if not a.startswith("_")][:60])

    await c.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
