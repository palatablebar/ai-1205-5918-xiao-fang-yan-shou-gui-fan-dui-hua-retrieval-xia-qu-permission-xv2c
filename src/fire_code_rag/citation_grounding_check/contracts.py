"""Typed contracts for sentence-by-sentence fire-code span verification."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class MemoSentence:
    """Single statement in an inspection verification memo referencing an exact clause span."""

    sentence_index: int
    statement_text: str
    cited_clause_id: str
    quoted_excerpt: str
    span_char_start: int
    span_char_end: int
    span_byte_start: int
    span_byte_end: int
    standard_code: str = ""
    clause_code: str = ""
    standard_family: str = "NATIONAL"
    citation_role: str = "PRIMARY"
    jurisdiction_note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "sentence_index": self.sentence_index,
            "statement_text": self.statement_text,
            "cited_clause_id": self.cited_clause_id,
            "quoted_excerpt": self.quoted_excerpt,
            "span_char_start": self.span_char_start,
            "span_char_end": self.span_char_end,
            "span_byte_start": self.span_byte_start,
            "span_byte_end": self.span_byte_end,
            "standard_code": self.standard_code,
            "clause_code": self.clause_code,
            "standard_family": self.standard_family,
            "citation_role": self.citation_role,
            "jurisdiction_note": self.jurisdiction_note,
        }


@dataclass(frozen=True)
class SentenceAuditDetail:
    """Verification verdict for a single memo sentence against active corpus spans."""

    sentence_index: int
    cited_clause_id: str
    grounded: bool
    is_revoked_citation: bool
    span_exact_match: bool
    reason_code: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "sentence_index": self.sentence_index,
            "cited_clause_id": self.cited_clause_id,
            "grounded": self.grounded,
            "is_revoked_citation": self.is_revoked_citation,
            "span_exact_match": self.span_exact_match,
            "reason_code": self.reason_code,
        }


@dataclass(frozen=True)
class GroundingAuditRequest:
    """Input bundle for grounding verification over synthesized or candidate memo sentences."""

    memo_sentences: tuple[MemoSentence, ...]
    active_clauses: tuple[dict[str, Any], ...]
    all_clauses: tuple[dict[str, Any], ...] = ()
    abstained: bool = False
    abstain_reason: str = ""


@dataclass(frozen=True)
class GroundingAuditResult:
    """Complete verification audit confirming exact active-clause spans and zero revoked citations."""

    verdict: str
    grounded_pass: bool
    total_sentences: int
    grounded_count: int
    ungrounded_count: int
    revoked_citation_count: int
    memo_sentences: tuple[MemoSentence, ...] = field(default_factory=tuple)
    details: tuple[SentenceAuditDetail, ...] = field(default_factory=tuple)
    primary_citation_id: str = ""
    dual_standard_applied: bool = False
    national_governance_note: str = ""
    local_governance_note: str = ""
    reason_code: str = "OK"

    def to_dict(self) -> dict[str, Any]:
        return {
            "verdict": self.verdict,
            "grounded_pass": self.grounded_pass,
            "total_sentences": self.total_sentences,
            "grounded_count": self.grounded_count,
            "ungrounded_count": self.ungrounded_count,
            "revoked_citation_count": self.revoked_citation_count,
            "primary_citation_id": self.primary_citation_id,
            "dual_standard_applied": self.dual_standard_applied,
            "national_governance_note": self.national_governance_note,
            "local_governance_note": self.local_governance_note,
            "reason_code": self.reason_code,
            "memo_sentences": [s.to_dict() for s in self.memo_sentences],
            "details": [d.to_dict() for d in self.details],
        }
