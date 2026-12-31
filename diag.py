"""
اسکریپت تشخیصی دکمه‌های تلگرام.
ربات را متوقف کن، بعد اجرا کن:  python3 diag.py 60
سپس در همان ۶۰ ثانیه، در تلگرام /start بزن و یک دکمه بزن.
"""
import json
import sys
import urllib.parse
import urllib.request

# آدرس تیکه‌تیکه ساخته می‌شود تا در چت به لینک تبدیل نشود
API = "https://api." + "telegram" + "." + "org/bot"


def read_token():
    for line in open(".env", encoding="utf-8"):
        if line.strip().startswith("TELEGRAM_BOT_TOKEN"):
            return line.strip().split("=", 1)[1]
    raise SystemExit("TELEGRAM_BOT_TOKEN در .env پیدا نشد")


def call(token, method, params=None):
    url = API + token + "/" + method
    if params:
        url += "?" + urllib.parse.urlencode(params)
    with urllib.request.urlopen(url, timeout=120) as r:
        return json.load(r)


def mask(t):
    return t[:8] + "***" + t[-4:] if len(t) > 14 else "***"


def main():
    wait = int(sys.argv[1]) if len(sys.argv) > 1 else 0
    token = read_token()
    print("توکن:", mask(token))

    me = call(token, "getMe")
    print("ربات:", me.get("result", {}).get("username"), "| id:", me.get("result", {}).get("id"))

    wh = call(token, "getWebhookInfo").get("result", {})
    print("webhook:", repr(wh.get("url")), "| pending:", wh.get("pending_update_count"),
          "| last_error:", wh.get("last_error_message"))

    print(f"\nدر حال گوش دادن تا {wait} ثانیه... حالا در تلگرام /start بزن و یک دکمه بزن.\n")
    data = call(token, "getUpdates", {"timeout": wait, "limit": 20, "allowed_updates": '["message","callback_query","edited_message"]'})
    ups = data.get("result", [])
    print("ok =", data.get("ok"), "| تعداد آپدیت دریافتی =", len(ups))
    found_cb = False
    for u in ups:
        if "callback_query" in u:
            found_cb = True
            cb = u["callback_query"]
            print("  ✅ callback_query →", repr(cb.get("data")), "| id:", cb.get("id"))
        elif "message" in u:
            print("  💬 message →", repr((u["message"].get("text") or "")[:40]))
        else:
            print("  ❔ نوع دیگر →", list(u.keys()))

    print()
    if found_cb:
        print("نتیجه: کلیک‌ها به تلگرام می‌رسند → مشکل در کد ربات است.")
    elif ups:
        print("نتیجه: پیام‌ها می‌رسند ولی هیچ callback_query نیامد →")
        print("         کلیک دکمه‌ها اصلاً ارسال نمی‌شود (سمت کلاینت/شبکه).")
    else:
        print("نتیجه: هیچ آپدیتی نیامد. شاید ربات هنوز روشن است یا چیزی زده نشد.")


if __name__ == "__main__":
    main()
