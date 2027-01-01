# -*- coding: utf-8 -*-
"""تست زمان‌بندی ورود دقیق سرِ کندل (Auto-close روی مرز دقیقه)."""
import os
import tempfile
import unittest

os.environ.setdefault("BOT_TOKEN", "test-token-1234567890")
import storage
_TEST_DB = os.path.join(tempfile.mkdtemp(), "timing_test.db")
storage.DB_PATH = _TEST_DB
storage.init_db()

import bot


class EntryScheduleTests(unittest.TestCase):
    BASE = 1700000100  # دقیقاً روی مرز دقیقه (1700000100 % 60 == 0)

    def test_boundary_is_exact_minute(self):
        self.assertEqual(self.BASE % 60, 0)

    def test_early_in_candle_enters_now_aligned_expiry(self):
        wait, dur, boundary = bot._entry_schedule(self.BASE + 5, 1)
        self.assertEqual(wait, 0.0)
        self.assertEqual(boundary, self.BASE)
        self.assertEqual(boundary + dur, self.BASE + 55)  # بستن روی مرز دقیقه
        self.assertEqual(dur, 55)

    def test_at_threshold_enters_now(self):
        wait, dur, boundary = bot._entry_schedule(self.BASE + 15, 1)
        self.assertEqual(wait, 0.0)
        self.assertEqual(dur, 45)
        self.assertEqual(boundary, self.BASE)

    def test_late_in_candle_waits_for_next(self):
        wait, dur, boundary = bot._entry_schedule(self.BASE + 16, 1)
        self.assertEqual(wait, 44.0)
        self.assertEqual(dur, 60)
        self.assertEqual(boundary, self.BASE + 60)

    def test_late_in_candle_wait_amount(self):
        wait, dur, boundary = bot._entry_schedule(self.BASE + 40, 1)
        self.assertEqual(wait, 20.0)
        self.assertEqual(boundary, self.BASE + 60)

    def test_timed_off_is_immediate_60(self):
        wait, dur, boundary = bot._entry_schedule(self.BASE + 40, 0)
        self.assertEqual(wait, 0.0)
        self.assertEqual(dur, 60)
        self.assertEqual(boundary, self.BASE)

    def test_storage_default_timed_on(self):
        storage.DB_PATH = _TEST_DB
        storage.init_db()
        u = storage.get_user(313131)
        self.assertEqual(int(u.get("timed_entry", 0)), 1)
        storage.update_user(313131, timed_entry=0)
        self.assertEqual(int(storage.get_user(313131).get("timed_entry", 1)), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
