#!/usr/bin/env bash
# آپدیت ربات از GitHub و ری‌استارت — استفاده:  bash update.sh
set -u
cd "$(dirname "$0")"

echo "==> وضعیت فعلی مخزن"
git remote -v 2>/dev/null || { echo "❌ این پوشه مخزن گیت نیست!"; exit 1; }
git status --short

echo
echo "==> دریافت تغییرات از GitHub"
if ! git pull --ff-only; then
  echo
  echo "⚠️  git pull تمیز نبود (تغییرات محلی داری)."
  echo "    اگر مطمئنی نسخه‌ی گیت‌هاب درست است، این را بزن:"
  echo "      git fetch origin && git reset --hard origin/main"
  exit 1
fi

echo
echo "==> نصب وابستگی‌های جدید (اگر اضافه شده باشد)"
pixi run -e python-dev python -m pip install -q -r requirements.txt || echo "(رد شد)"

echo
echo "==> ری‌استارت ربات"
pkill -9 -f "main.py" 2>/dev/null
sleep 3
nohup pixi run -e python-dev python main.py > bot.log 2>&1 &
sleep 6

echo
echo "==> لاگ (توکن پاک‌سازی شده):"
tail -20 bot.log | sed -E 's/bot[0-9]+:[A-Za-z0-9_-]+/bot***/g'
echo
echo "✅ تمام. دستورهای مفید:"
echo "   tail -f bot.log        مشاهده زنده لاگ"
echo "   pkill -f main.py       توقف ربات"
