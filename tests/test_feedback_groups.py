"""Pair-feedback grouping invariants."""
import unittest
from dataclasses import dataclass

from core.feedback import canonical_pair
from core.group_feedback import filter_segment_edges, split_group_by_ignored_pairs


@dataclass
class Media:
    path: str


class FeedbackGroupTests(unittest.TestCase):
    def test_rejected_segment_edge_does_not_claim_either_endpoint(self):
        edges = {
            (0, 1): ("segment", object()),
            (0, 2): ("segment", object()),
            (1, 3): ("segment", object()),
            (2, 3): ("same", object()),
        }
        filtered = filter_segment_edges(edges, lambda i, j: (i, j) == (0, 1))
        self.assertNotIn((0, 1), filtered)
        self.assertIn((0, 2), filtered)
        self.assertIn((1, 3), filtered)
        self.assertNotIn((2, 3), filtered)

    def test_rejected_pair_never_reconnects_via_third_member(self):
        files = [Media('/tmp/A.mp4'), Media('/tmp/B.mp4'), Media('/tmp/C.mp4')]
        ignored = {canonical_pair('/tmp/A.mp4', '/tmp/B.mp4')}
        parts = split_group_by_ignored_pairs(files, ignored, canonical_pair)
        for part in parts:
            paths = [m.path for m in part]
            for i, a in enumerate(paths):
                for b in paths[i + 1:]:
                    self.assertNotIn(canonical_pair(a, b), ignored)
        self.assertEqual(sorted(len(p) for p in parts), [1, 2])

    def test_no_rejections_keeps_original_group(self):
        files = [Media('/tmp/A.mp4'), Media('/tmp/B.mp4'), Media('/tmp/C.mp4')]
        parts = split_group_by_ignored_pairs(files, set(), canonical_pair)
        self.assertEqual([len(p) for p in parts], [3])

    def test_two_mutually_ignored_pairs_become_singletons(self):
        files = [Media('/tmp/A.mp4'), Media('/tmp/B.mp4'), Media('/tmp/C.mp4')]
        ignored = {canonical_pair(a.path, b.path)
                   for i, a in enumerate(files) for b in files[i + 1:]}
        parts = split_group_by_ignored_pairs(files, ignored, canonical_pair)
        self.assertEqual([len(p) for p in parts], [1, 1, 1])


if __name__ == '__main__':
    unittest.main()
