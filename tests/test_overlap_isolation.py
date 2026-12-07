"""Regression tests for same-code overlap isolation by standard family and jurisdiction.

Rule: when two versions share a clause_code and their half-open windows overlap,
they only form a hard ``REVISION_INTERVAL_OVERLAP`` conflict when BOTH conditions
hold: same standard-system family (national GB vs local) AND intersecting
applicable jurisdiction. Otherwise the overlap is isolated across the differing
dimension and the non-conflicting clauses remain recallable.
"""

from __future__ import annotations

import unittest

from fire_code_rag.code_revision_chain import CodeRevisionChainService, RevisionFilterRequest
from fire_code_rag.core import OverlapRevisionError


def _clause(
    clause_id: str,
    standard_code: str,
    brigade_scope: str = "*",
    battalion_scope: str = "*",
    eff_from: str = "2025-01-01T00:00:00Z",
    eff_to: str | None = None,
) -> dict:
    return {
        "clause_id": clause_id,
        "clause_code": "4.1.4",
        "standard_code": standard_code,
        "version_tag": "v1",
        "status": "ACTIVE",
        "eff_from": eff_from,
        "eff_to": eff_to,
        "brigade_scope": brigade_scope,
        "battalion_scope": battalion_scope,
        "raw_text": f"text-{clause_id}",
    }


class TestOverlapIsolationByFamilyAndJurisdiction(unittest.TestCase):
    def setUp(self) -> None:
        self.service = CodeRevisionChainService()
        self.query_time = "2026-05-01T00:00:00Z"

    def test_cross_family_overlap_is_isolated_not_conflicting_and_both_recallable(self) -> None:
        """National GB and local HZ versions of clause 4.1.4 overlap in time but not in family."""
        clauses = (
            _clause("GB-4.1.4", "GB 55037-2022", eff_from="2023-06-01T00:00:00Z"),
            _clause("HZ-4.1.4", "HZ-XF-2025", brigade_scope="HZ-ZHIDUI-01",
                    battalion_scope="XH-DADUI-01", eff_from="2025-01-01T00:00:00Z"),
        )
        res = self.service.filter_effective(
            RevisionFilterRequest(query_time=self.query_time, clauses=clauses)
        )
        self.assertEqual(len(res.overlap_conflicts), 1)
        conflict = res.overlap_conflicts[0]
        self.assertFalse(conflict.is_conflict)
        self.assertFalse(conflict.same_standard_family)
        self.assertTrue(conflict.jurisdiction_overlap)  # GB wildcard applies everywhere
        # Non-conflicting clauses stay recallable.
        self.assertEqual(set(res.active_clause_ids), {"GB-4.1.4", "HZ-4.1.4"})
        self.assertEqual(set(res.isolated_overlap_ids), {"GB-4.1.4", "HZ-4.1.4"})
        self.assertEqual(res.reason_code, "OK")

    def test_same_family_disjoint_jurisdiction_overlap_is_isolated(self) -> None:
        """Two local versions overlap in time but govern disjoint brigades."""
        clauses = (
            _clause("HZ-4.1.4", "HZ-XF-2025", brigade_scope="HZ-ZHIDUI-01",
                    battalion_scope="XH-DADUI-01"),
            _clause("NB-4.1.4", "NB-XF-2024", brigade_scope="NB-ZHIDUI-02",
                    battalion_scope="BL-DADUI-02"),
        )
        res = self.service.filter_effective(
            RevisionFilterRequest(query_time=self.query_time, clauses=clauses)
        )
        conflict = res.overlap_conflicts[0]
        self.assertFalse(conflict.is_conflict)
        self.assertTrue(conflict.same_standard_family)  # both LOCAL family
        self.assertFalse(conflict.jurisdiction_overlap)
        self.assertEqual(set(res.active_clause_ids), {"HZ-4.1.4", "NB-4.1.4"})
        self.assertEqual(res.reason_code, "OK")

    def test_same_family_same_jurisdiction_overlap_is_hard_conflict_and_isolated(self) -> None:
        """Two GB versions overlapping in time for the same jurisdiction must be blocked."""
        clauses = (
            _clause("GB-A", "GB 55037-2022", eff_from="2023-06-01T00:00:00Z",
                    eff_to="2026-01-01T00:00:00Z"),
            _clause("GB-B", "GB 55038-2022", eff_from="2025-10-01T00:00:00Z"),
        )
        res = self.service.filter_effective(
            RevisionFilterRequest(query_time=self.query_time, clauses=clauses)
        )
        conflict = res.overlap_conflicts[0]
        self.assertTrue(conflict.is_conflict)
        self.assertTrue(conflict.same_standard_family)
        self.assertTrue(conflict.jurisdiction_overlap)
        # Hard-conflicted clauses are isolated out of the active set.
        self.assertEqual(res.active_clause_ids, ())
        self.assertEqual(res.reason_code, "REVISION_INTERVAL_OVERLAP")

        with self.assertRaises(OverlapRevisionError):
            self.service.filter_effective(
                RevisionFilterRequest(query_time=self.query_time, clauses=clauses, strict_overlap=True)
            )

    def test_strict_mode_does_not_reject_cross_family_isolated_overlap(self) -> None:
        """strict_overlap only raises on genuine same-family/same-jurisdiction conflicts."""
        clauses = (
            _clause("GB-4.1.4", "GB 55037-2022", eff_from="2023-06-01T00:00:00Z"),
            _clause("HZ-4.1.4", "HZ-XF-2025", brigade_scope="HZ-ZHIDUI-01",
                    battalion_scope="XH-DADUI-01"),
        )
        res = self.service.filter_effective(
            RevisionFilterRequest(query_time=self.query_time, clauses=clauses, strict_overlap=True)
        )
        self.assertEqual(len(res.active_clause_ids), 2)


if __name__ == "__main__":
    unittest.main()
