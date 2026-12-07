"""Regression tests for jurisdiction-tree affiliation blocking and GB/local dual citation governance.

Covers:
- brigade/battalion not affiliated on the active jurisdiction tree -> hard 403 block;
- jurisdiction rule updates and rollback invalidate stale permission judgments;
- national (GB) standard is the primary citation while co-applied local standards
  are marked as local acceptance-exception supplements with governance scope notes.
"""

from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path

from fire_code_rag.citation_grounding_check import CitationGroundingCheckService
from fire_code_rag.clause_hybrid_retriever import RetrievalCandidate, RetrievalResult
from fire_code_rag.core import AclViolationError, ConfigHashMismatchError, FireWalStore
from fire_code_rag.district_acl_pruner import (
    AclPruneRequest,
    DistrictAclPrunerService,
    InspectorPrincipal,
)
from fire_code_rag.fire_corpus_version_db import (
    AclPolicyUpdateRequest,
    FireCorpusVersionDbService,
    RollbackVersionRequest,
)
from fire_code_rag.code_revision_chain import CodeRevisionChainService
from fire_code_rag.fire_rag_transcript import FireRagTranscriptService
from fire_code_rag.server import create_app


SAMPLE_DIR = Path(__file__).resolve().parents[1] / "sample_data"
CONFIG_DIR = Path(__file__).resolve().parents[1] / "configs"


class TestJurisdictionTreeAffiliation(unittest.TestCase):
    """Inquiries whose brigade and battalion are unrelated on the tree must be blocked."""

    def setUp(self) -> None:
        with (SAMPLE_DIR / "fire_code_clauses.json").open("r", encoding="utf-8") as handle:
            self.clauses = tuple(json.load(handle))
        with (CONFIG_DIR / "fire_acl_policies.json").open("r", encoding="utf-8") as handle:
            self.policies = json.load(handle)
        self.service = DistrictAclPrunerService(policies=self.policies)

    def test_cross_tree_battalion_blocked_before_retrieval(self) -> None:
        """BL-DADUI-02 belongs to NB brigade, not HZ -> over-privileged inquiry blocked."""
        principal = InspectorPrincipal(
            brigade_id="HZ-ZHIDUI-01",
            battalion_id="BL-DADUI-02",
            role="FIELD_INSPECTOR",
        )
        with self.assertRaises(AclViolationError) as ctx:
            self.service.prune(AclPruneRequest(principal=principal, clauses=self.clauses))
        self.assertEqual(ctx.exception.reason_code, "ACL_JURISDICTION_DENIED")
        self.assertEqual(ctx.exception.status_code, 403)

    def test_unknown_brigade_blocked(self) -> None:
        principal = InspectorPrincipal(
            brigade_id="UNKNOWN-ZHIDUI-99",
            battalion_id="XH-DADUI-01",
            role="FIELD_INSPECTOR",
        )
        with self.assertRaises(AclViolationError):
            self.service.prune(AclPruneRequest(principal=principal, clauses=self.clauses))

    def test_affiliated_principal_validates_tree_and_keeps_flat_acl(self) -> None:
        principal = InspectorPrincipal(
            brigade_id="HZ-ZHIDUI-01",
            battalion_id="XH-DADUI-01",
            role="FIELD_INSPECTOR",
        )
        res = self.service.prune(AclPruneRequest(principal=principal, clauses=self.clauses))
        self.assertTrue(res.jurisdiction_tree_validated)
        self.assertIn("HZ-LOCAL-2025-12", res.authorized_clause_ids)
        # Decisions now carry the standard-family classification.
        local_decision = next(d for d in res.decisions if d.clause_id == "HZ-LOCAL-2025-12")
        national_decision = next(d for d in res.decisions if d.clause_id == "GB55037-2022-4.1.4")
        self.assertEqual(local_decision.standard_family, "LOCAL")
        self.assertEqual(national_decision.standard_family, "NATIONAL")

    def test_senior_cross_battalion_still_must_be_affiliated_on_tree(self) -> None:
        """Cross-battalion role allowance never bypasses the brigade-tree affiliation check."""
        principal = InspectorPrincipal(
            brigade_id="NB-ZHIDUI-02",
            battalion_id="XH-DADUI-01",  # XH belongs to HZ, not NB
            role="SENIOR_INSPECTOR",
        )
        with self.assertRaises(AclViolationError):
            self.service.prune(AclPruneRequest(principal=principal, clauses=self.clauses))


class TestJurisdictionRuleUpdateInvalidation(unittest.TestCase):
    """Rule updates/rollback must invalidate permission judgments derived from old rules."""

    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.store = FireWalStore(
            db_path=Path(self.tmpdir.name) / "policy.db", config_dir=CONFIG_DIR
        )
        self.meta = self.store.ensure_seeded(sample_dir=SAMPLE_DIR)
        self.acl = DistrictAclPrunerService(store=self.store)
        self.rev_chain = CodeRevisionChainService(store=self.store)
        self.transcripts = FireRagTranscriptService(store=self.store)
        self.db_svc = FireCorpusVersionDbService(
            store=self.store,
            acl_pruner=self.acl,
            revision_chain=self.rev_chain,
            transcript_service=self.transcripts,
        )

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def _principal(self) -> InspectorPrincipal:
        return InspectorPrincipal(brigade_id="HZ-ZHIDUI-01", battalion_id="XH-DADUI-01")

    def test_policy_update_broadcasts_and_stale_hash_rejected(self) -> None:
        # Prime the ACL cache under revision 1.
        first = self.acl.prune(
            AclPruneRequest(principal=self._principal(), expected_config_hash=self.meta["config_hash"])
        )
        self.assertEqual(first.config_hash, self.meta["config_hash"])

        policies = self.store.load_acl_policies()
        new_policies = copy.deepcopy(policies)
        new_policies["policy_version"] = "2026.12-adjust"
        mutation = self.db_svc.update_acl_policies(
            AclPolicyUpdateRequest(
                expected_revision=self.meta["revision"],
                new_policies=new_policies,
                reason="辖区规则更新测试",
            )
        )
        self.assertEqual(mutation.action, "ACL_POLICY_UPDATE")
        self.assertNotEqual(mutation.new_config_hash, self.meta["config_hash"])
        self.assertEqual(self.acl.cache_invalidations, 1)
        self.assertEqual(self.acl.cached_config_hash, "")
        self.assertEqual(
            set(mutation.notified_modules),
            {"district_acl_pruner", "code_revision_chain", "fire_rag_transcript"},
        )

        # A judgment still carrying the old hash is rejected as stale.
        with self.assertRaises(ConfigHashMismatchError):
            self.acl.prune(
                AclPruneRequest(
                    principal=self._principal(),
                    expected_config_hash=self.meta["config_hash"],
                )
            )

        # The store now serves the updated policy state.
        self.assertEqual(self.store.load_acl_policies()["policy_version"], "2026.12-adjust")

    def test_tree_change_blocks_previously_allowed_principal_until_rollback(self) -> None:
        policies = self.store.load_acl_policies()
        adjusted = copy.deepcopy(policies)
        # Remove XH-DADUI-01 from the HZ brigade subtree.
        adjusted["jurisdiction_tree"]["ZJ-ZONGDUI"]["HZ-ZHIDUI-01"] = ["SC-DADUI-02", "BJ-DADUI-03"]
        mutation = self.db_svc.update_acl_policies(
            AclPolicyUpdateRequest(
                expected_revision=self.meta["revision"],
                new_policies=adjusted,
                reason="辖区树调整移除西湖大队",
            )
        )

        # The previously permitted HZ/XH principal is now cross-tree and blocked.
        with self.assertRaises(AclViolationError):
            self.acl.prune(AclPruneRequest(principal=self._principal()))

        # Rollback restores the original tree and re-enables the principal.
        rollback = self.db_svc.rollback_version(
            RollbackVersionRequest(expected_revision=mutation.to_revision, target_revision=self.meta["revision"])
        )
        self.assertEqual(rollback.new_config_hash, self.meta["config_hash"])
        restored = self.acl.prune(AclPruneRequest(principal=self._principal()))
        self.assertTrue(restored.jurisdiction_tree_validated)
        self.assertGreater(len(restored.authorized_clause_ids), 0)

    def test_stale_revision_policy_update_rejected(self) -> None:
        with self.assertRaises(Exception):
            self.db_svc.update_acl_policies(
                AclPolicyUpdateRequest(
                    expected_revision=999,
                    new_policies={"roles": {}},
                )
            )


class TestNationalPrimaryCitationOrdering(unittest.TestCase):
    """GB standard leads the memo as primary citation; local standards supplement it."""

    def setUp(self) -> None:
        self.service = CitationGroundingCheckService()
        self.gb_candidate = RetrievalCandidate(
            clause_id="GB50067-2014-5.1.1",
            clause_code="5.1.1",
            standard_code="GB 50067-2014",
            version_tag="2014.v1",
            raw_text="地下汽车库的耐火等级应为一级；设置自动灭火系统的地下汽车库每个防火分区最大允许建筑面积不应大于4000平方米。",
            sparse_score=2.0,
            dense_score=0.3,
            exact_code_bonus=0.0,
            raw_logit=1.0,
            calibrated_prob=0.4,
            standard_family="NATIONAL",
            brigade_scope="*",
            battalion_scope="*",
        )
        self.local_candidate = RetrievalCandidate(
            clause_id="HZ-LOCAL-2025-12",
            clause_code="HZ-12",
            standard_code="HZ-XF-2025",
            version_tag="2025.v1",
            raw_text="西湖大队辖区地下轨道换乘站及配套地下车库验收时，防火卷帘降落联动信号反馈时间不得超过30秒。",
            sparse_score=3.5,
            dense_score=0.9,
            exact_code_bonus=3.5,
            raw_logit=2.5,
            calibrated_prob=0.6,
            standard_family="LOCAL",
            brigade_scope="HZ-ZHIDUI-01",
            battalion_scope="XH-DADUI-01",
        )

    def _retrieval(self, candidates: tuple[RetrievalCandidate, ...]) -> RetrievalResult:
        return RetrievalResult(
            query="地下车库防火卷帘联动",
            config_hash="h1",
            status_code="OK",
            ood_rejected=False,
            free_energy=-0.8,
            max_alignment=0.9,
            max_confidence=0.6,
            empty_set_count=0,
            candidates=candidates,
        )

    def test_national_standard_becomes_primary_even_when_local_scores_higher(self) -> None:
        # Local candidate ranks first by retrieval score, but GB must lead the memo.
        retrieval = self._retrieval((self.local_candidate, self.gb_candidate))
        active_clauses = tuple(
            {
                "clause_id": c.clause_id,
                "status": "ACTIVE",
                "raw_text": c.raw_text,
            }
            for c in retrieval.candidates
        )
        audit = self.service.synthesize_and_verify(retrieval, active_clauses, active_clauses)
        self.assertTrue(audit.grounded_pass)
        self.assertEqual(audit.primary_citation_id, "GB50067-2014-5.1.1")
        self.assertTrue(audit.dual_standard_applied)
        roles = {s.cited_clause_id: s.citation_role for s in audit.memo_sentences}
        self.assertEqual(roles["GB50067-2014-5.1.1"], "PRIMARY")
        self.assertEqual(roles["HZ-LOCAL-2025-12"], "LOCAL_SUPPLEMENT")
        self.assertIn("统一审查", audit.national_governance_note)
        self.assertIn("本地验收例外", audit.local_governance_note)
        self.assertIn("HZ-ZHIDUI-01/XH-DADUI-01", audit.local_governance_note)
        # Primary citation is the first memo sentence.
        self.assertEqual(audit.memo_sentences[0].cited_clause_id, "GB50067-2014-5.1.1")

    def test_local_only_candidates_keep_local_primary(self) -> None:
        retrieval = self._retrieval((self.local_candidate,))
        active_clauses = ({"clause_id": "HZ-LOCAL-2025-12", "status": "ACTIVE",
                           "raw_text": self.local_candidate.raw_text},)
        audit = self.service.synthesize_and_verify(retrieval, active_clauses, active_clauses)
        self.assertEqual(audit.primary_citation_id, "HZ-LOCAL-2025-12")
        self.assertFalse(audit.dual_standard_applied)
        self.assertEqual(audit.national_governance_note, "")


class TestEndToEndDualCitationMemo(unittest.TestCase):
    """The assembled transcript marks the primary citation and the GB/local scope split."""

    def test_ask_pipeline_marks_primary_and_governance_split(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            router = create_app(db_path=Path(tmpdir) / "dual.db", sample_dir=SAMPLE_DIR)
            code, body = router.dispatch(
                "POST",
                "/api/v1/fire-rag/ask",
                {
                    "session_id": "dual-1",
                    "query": "地下车库防火卷帘降落联动信号反馈和防火分区面积怎么核查？",
                    "brigade_id": "HZ-ZHIDUI-01",
                    "battalion_id": "XH-DADUI-01",
                    "role": "FIELD_INSPECTOR",
                    "query_time": "2026-05-15T10:30:00Z",
                },
            )
            self.assertEqual(code, 200)
            self.assertTrue(body["grounded_pass"])
            self.assertTrue(body["primary_citation_id"].startswith("GB"))
            memo = "\n".join(body["verification_memo"])
            self.assertIn("[主引文]", memo)
            self.assertIn("[适用分工·国标]", memo)
            self.assertIn("[适用分工·地标]", memo)
            # The local HZ clause is retained as a local supplement, not pruned.
            cited = {s["cited_clause_id"] for s in body["payload"]["grounding"]["memo_sentences"]}
            roles = {s["cited_clause_id"]: s["citation_role"]
                     for s in body["payload"]["grounding"]["memo_sentences"]}
            self.assertIn("HZ-LOCAL-2025-12", cited)
            self.assertEqual(roles.get("HZ-LOCAL-2025-12"), "LOCAL_SUPPLEMENT")

    def test_cross_tree_inquiry_returns_403_via_router(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            router = create_app(db_path=Path(tmpdir) / "block.db", sample_dir=SAMPLE_DIR)
            code, body = router.dispatch(
                "POST",
                "/api/v1/fire-rag/ask",
                {
                    "query": "防火分区面积",
                    "brigade_id": "HZ-ZHIDUI-01",
                    "battalion_id": "BL-DADUI-02",  # affiliated with NB, not HZ
                    "role": "FIELD_INSPECTOR",
                },
            )
            self.assertEqual(code, 403)
            self.assertEqual(body["reason_code"], "ACL_JURISDICTION_DENIED")


if __name__ == "__main__":
    unittest.main()
