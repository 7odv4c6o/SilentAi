# 📤 آپلود پروژه روی GitHub — بدون نصب هیچ برنامه‌ای

> بعد از این کار، لینک ریپو رو توی Altare بذار و تمام.

## قدم ۱: ساخت ریپو

1. برو به [github.com](https://github.com) و لاگین کن (اگه اکانت نداری، Sign up بزن — رایگانه)
2. گوشه بالا-راست روی **+** بزن → **New repository**
3. تنظیمات:
   - **Repository name:** `pocket-bot`
   - **Public** رو انتخاب کن ✅ (Altare به ریپوی عمومی نیاز داره)
   - ✅ **Add a README file** رو تیک بزن
4. **Create repository**

## قدم ۲: آپلود فایل‌ها (کشیدن و رها کردن)

1. توی صفحه‌ی ریپو روی **Add file** → **Upload files** بزن
2. پوشه‌ی unzip شده‌ی `pocket-bot` رو باز کن
3. این فایل‌ها رو با موس بکش و بنداز توی صفحه:

```
bot.py
analysis.py
pocket_client.py
storage.py
requirements.txt
README.md
README_FA.md
test_analysis.py
.gitignore
```

4. پایین صفحه **Commit changes** بزن ✅

> ⚠️ **فایل `.env` رو هرگز آپلود نکن** — توکن رباتت لو می‌ره.
> توکن فقط توی Environment variables خود Altare وارد می‌شه.
> (`.gitignore` رو گذاشتم که خودش جلوی این کار رو بگیره)

## قدم ۳: گرفتن لینک

روی دکمه‌ی سبز **Code** بزن و لینک رو کپی کن. شبیه این می‌شه:

```
https://github.com/USERNAME/pocket-bot
```

## قدم ۴: در Altare

1. برگرد به Altare → تب **GitHub**
2. لینک ریپو رو بذار (یا فقط بنویس `USERNAME/pocket-bot`)
3. **Branch:** `main` | **Folder:** `./`
4. Runtime: **Python 3.13**
5. Install command: `pip install -r requirements.txt`
6. Start command: `python bot.py`
7. **Environment variables:** `TELEGRAM_BOT_TOKEN` = توکن BotFather
8. **Deploy** 🚀

## نکته

بعد از این، هر تغییری که توی GitHub بدی، Altare خودکار دیپلوی می‌کنه — دیگه لازم نیست دستی آپلود کنی.
