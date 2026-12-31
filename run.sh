#!/usr/bin/env bash
# اجرای ربات در کانتینر Uppcoder
# استفاده:  bash run.sh
set -u

echo "==> git pull"
git pull || echo "(git pull انجام نشد — رد می‌شود)"

echo "==> توقف نسخه قبلی"
pkill -f "python main.py" 2>/dev/null
sleep 2

if [ ! -f .env ] && [ -z "${TELEGRAM_BOT_TOKEN:-}" ]; then
  echo "❌ توکن پیدا نشد! اول .env بساز:"
  echo "   echo 'TELEGRAM_BOT_TOKEN=توکن_تو' > .env"
  exit 1
fi

echo "==> نصب وابستگی‌ها (اگر لازم بود)"
pixi run -e python-dev python -m pip install -q -r requirements.txt || echo "(نصب pip ناموفق — احتمالاً از قبل نصب است)"

echo "==> اجرای ربات در پس‌زمینه"
nohup pixi run -e python-dev python main.py > bot.log 2>&1 &
sleep 5

echo "==> ۲۰ خط آخر لاگ:"
tail -20 bot.log
echo
echo "✅ اگر '🤖 Bot started...' دیدی یعنی ربات آنلاین است."
echo "   مشاهده لاگ زنده:  tail -f bot.log"
echo "   توقف ربات:        pkill -f 'python main.py'"
