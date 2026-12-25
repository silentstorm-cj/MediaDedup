"""Unit tests for durable non-duplicate pair feedback."""
from __future__ import annotations

import os
import tempfile
import unittest

from core import feedback


class FeedbackTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="md-feedback-")
        self.db = os.path.join(self.tmp.name, "feedback.sqlite")
        self.a = os.path.join(self.tmp.name, "clip-a.mp4")
        self.b = os.path.join(self.tmp.name, "clip-b.mp4")
        self.c = os.path.join(self.tmp.name, "clip-c.mp4")
        for path in (self.a, self.b, self.c):
            with open(path, "wb") as f:
                f.write(b"test")

    def tearDown(self):
        self.tmp.cleanup()

    def test_pair_order_and_repeated_mark_are_idempotent(self):
        pair_ab = feedback.mark_not_duplicate(self.a, self.b, "different camera", db_file=self.db)
        pair_ba = feedback.mark_not_duplicate(self.b, self.a, "different camera", db_file=self.db)
        self.assertEqual(pair_ab, pair_ba)
        self.assertTrue(feedback.is_ignored(self.a, self.b, db_file=self.db))
        self.assertTrue(feedback.is_ignored(self.b, self.a, db_file=self.db))
        self.assertEqual(len(feedback.list_ignored(db_file=self.db)), 1)

    def test_canonical_real_paths(self):
        alias = os.path.join(self.tmp.name, "alias.mp4")
        os.symlink(self.a, alias)
        feedback.mark_not_duplicate(alias, self.b, db_file=self.db)
        self.assertTrue(feedback.is_ignored(self.a, self.b, db_file=self.db))

    def test_filter_to_scanned_paths(self):
        feedback.mark_not_duplicate(self.a, self.b, db_file=self.db)
        feedback.mark_not_duplicate(self.a, self.c, db_file=self.db)
        self.assertEqual(feedback.get_ignored_pairs([self.a, self.b], db_file=self.db),
                         {feedback.canonical_pair(self.a, self.b)})

    def test_batch_mark_all_pairs_and_base_pairs(self):
        paths = [self.a, self.b, self.c]
        all_pairs = feedback.feedback_pairs(paths)
        self.assertEqual(len(all_pairs), 3)
        self.assertEqual(feedback.mark_not_duplicate_pairs(all_pairs, "batch", db_file=self.db),
                         set(all_pairs))
        self.assertEqual(len(feedback.list_ignored(db_file=self.db)), 3)
        self.assertTrue(feedback.clear_feedback(db_file=self.db))
        base_pairs = feedback.feedback_pairs(paths + [self.a], self.b)
        self.assertEqual(len(base_pairs), 2)
        self.assertNotIn(feedback.canonical_pair(self.a, self.c),
                         feedback.mark_not_duplicate_pairs(base_pairs, "base", db_file=self.db))
        self.assertTrue(feedback.is_ignored(self.b, self.a, db_file=self.db))
        self.assertTrue(feedback.is_ignored(self.c, self.b, db_file=self.db))
        self.assertFalse(feedback.is_ignored(self.a, self.c, db_file=self.db))
        with self.assertRaises(ValueError):
            feedback.feedback_pairs(paths, os.path.join(self.tmp.name, "absent.mp4"))

    def test_invalid_batch_is_atomic(self):
        with self.assertRaises(ValueError):
            feedback.mark_not_duplicate_pairs([(self.a, self.b), (self.a, self.a)], db_file=self.db)
        self.assertEqual(feedback.list_ignored(db_file=self.db), [])

    def test_self_pair_rejected(self):
        with self.assertRaises(ValueError):
            feedback.mark_not_duplicate(self.a, self.a, db_file=self.db)

    def test_unmark_restores_pair(self):
        feedback.mark_not_duplicate(self.a, self.b, db_file=self.db)
        self.assertTrue(feedback.unmark_not_duplicate(self.b, self.a, db_file=self.db))
        self.assertFalse(feedback.is_ignored(self.a, self.b, db_file=self.db))
        self.assertFalse(feedback.unmark_not_duplicate(self.a, self.b, db_file=self.db))

    def test_clear_feedback_is_explicit_and_local(self):
        feedback.mark_not_duplicate(self.a, self.b, db_file=self.db)
        self.assertTrue(feedback.clear_feedback(db_file=self.db))
        self.assertFalse(feedback.is_ignored(self.a, self.b, db_file=self.db))


if __name__ == "__main__":
    unittest.main()
