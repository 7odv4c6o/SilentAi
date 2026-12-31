"""تست خودکفای دکمه: یک پیام با یک دکمه می‌فرستد و ۱۲۰ ثانیه منتظر کلیک می‌ماند.
اجرا:  python3 btntest.py
"""
import json
import time
import urllib.parse
import urllib.request

API = "https://api." + "telegram" + "." + "org/bot"


def read_token():
    for line in open(".env", encoding="utf-8"):
        if line.strip().startswith("TELEGRAM_BOT_TOKEN"):
            return line.strip().split("=", 1)[1]
    raise SystemExit("توکن در .env پیدا نشد")


def call(token, method, params=None):
    url = API + token + "/" + method
    if params:
        url += "?" + urllib.parse.urlencode(params)
    with urllib.request.urlopen(url, timeout=120) as r:
        return json.load(r)


def main():
    token = read_token()

    # آخرین chat_id را از آپدیت‌های قبلی پیدا کن
    ups = call(token, "getUpdates", {"timeout": 0, "limit": 20}).get("result", [])
    chat_id = None
    for u in ups:
        m = u.get("message") or (u.get("callback_query") or {}).get("message")
        if m:
            chat_id = m["chat"]["id"]
    if chat_id is None:
        raise SystemExit("❌ chat_id پیدا نشد — اول در تلگرام به ربات /start بده")

    keyboard = {"inline_keyboard": [[{"text": "🔘 تست دکمه — بزن", "callback_data": "btn_test"}]]}
    sent = call(token, "sendMessage", {
        "chat_id": chat_id,
        "text": "تست دکمه: روی دکمه زیر بزن. اگر پیام «✅ دکمه کار کرد» آمد، مشکل از پیام‌های قدیمی بود.",
        "reply_markup": json.dumps(keyboard),
    })
    print("پیام تست ارسال شد →", sent.get("ok"), "| chat_id:", chat_id)
    print("\n>>> حالا در تلگرام روی دکمه «🔘 تست دکمه — بزن» بزن <<<\n")

    offset = ups[-1]["update_id"] + 1 if ups else 0
    deadline = time.time() + 120
    got = False
    while time.time() < deadline:
        d = call(token, "getUpdates", {
            "timeout": 30, "offset": offset,
            "allowed_updates": '["message","callback_query"]',
        })
        for u in d.get("result", []):
            offset = u["update_id"] + 1
            if "callback_query" in u:
                got = True
                cb = u["callback_query"]
                print("✅ CALLBACK RECEIVED:", cb.get("data"))
                call(token, "answerCallbackQuery", {"callback_query_id": cb["id"], "text": "✅ دکمه کار کرد"})
                call(token, "sendMessage", {"chat_id": chat_id, "text": "✅ دکمه کار کرد — ربات سالمه!"})
            elif "message" in u:
                print("💬 message:", repr((u["message"].get("text") or "")[:40]))
        if got:
            break

    print()
    if got:
        print("نتیجه: کلیک‌ها سالم‌اند → مشکل از پیام‌های قدیمی/کد ربات بود.")
    else:
        print("نتیجه: حتی این دکمه تازه هم کلیک نشد → کلیک‌ها از سمت کلاینت تلگرام ارسال نمی‌شوند.")


if __name__ == "__main__":
    main()
