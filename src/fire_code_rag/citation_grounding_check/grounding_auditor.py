"""Sentence-level span matching and zero-revoked-citation verification engine."""

from __future__ import annotations

from typing import Any

from ..clause_hybrid_retriever.contracts import RetrievalCandidate
from ..core import (
    REASON_OK,
    REASON_REVOKED_CITED,
    REASON_SPAN_MISMATCH,
    STANDARD_FAMILY_LOCAL,
    STANDARD_FAMILY_NATIONAL,
    classify_standard_family,
    describe_jurisdiction_scope,
)
from .contracts import GroundingAuditResult, MemoSentence, SentenceAuditDetail


def order_candidates_with_national_primary(
    candidates: tuple[RetrievalCandidate, ...],
) -> tuple[tuple[RetrievalCandidate, ...], str]:
    """Order candidates so the national standard leads as the primary citation.

    Retrieval ranking (hybrid score order) is preserved; only when at least one
    national (GB) candidate is present does the highest-ranked national candidate
    move to the front as the primary citation. Local (DB/brigade) clauses that
    co-apply on the same clause code follow as local acceptance-exception
    supplements. If no national candidate exists, the top local candidate is the
    primary citation.
    """
    if not candidates:
        return (), ""

    national_indices = [
        idx for idx, cand in enumerate(candidates)
        if classify_standard_family(cand.standard_code) == STANDARD_FAMILY_NATIONAL
    ]
    if national_indices:
        primary_idx = national_indices[0]
        primary = candidates[primary_idx]
        remaining = [cand for idx, cand in enumerate(candidates) if idx != primary_idx]
        ordered = (primary, *remaining)
        return ordered, primary.clause_id

    return tuple(candidates), candidates[0].clause_id


def build_memo_from_candidates(
    candidates: tuple[RetrievalCandidate, ...],
    max_sentences: int = 3,
) -> tuple[MemoSentence, ...]:
    """Synthesize inspection memo sentences anchored to exact character and UTF-8 byte spans.

    The national standard is marked as the primary citation (``PRIMARY``) for
    unified review; co-applying local standards are marked ``LOCAL_SUPPLEMENT``
    and carry a governance note describing the local acceptance exception and the
    jurisdiction it governs.
    """
    ordered, primary_id = order_candidates_with_national_primary(candidates)
    sentences: list[MemoSentence] = []
    for idx, cand in enumerate(ordered[:max_sentences], start=1):
        raw_text = cand.raw_text
        # Pick primary sentence segment up to the first period/semicolon or full clause
        split_pos = len(raw_text)
        for sep in ("。", "；"):
            pos = raw_text.find(sep)
            if pos > 0:
                split_pos = min(split_pos, pos + 1)
        excerpt = raw_text[:split_pos]
        char_start = 0
        char_end = len(excerpt)
        byte_start = 0
        byte_end = len(excerpt.encode("utf-8"))

        family = classify_standard_family(cand.standard_code)
        is_primary = cand.clause_id == primary_id
        citation_role = "PRIMARY" if is_primary else (
            "LOCAL_SUPPLEMENT" if family == STANDARD_FAMILY_LOCAL else "NATIONAL_SUPPORTING"
        )
        jurisdiction_note = describe_jurisdiction_scope(cand.brigade_scope, cand.battalion_scope)
        role_prefix = "主引文" if is_primary else (
            "地方补充（本地验收例外）" if family == STANDARD_FAMILY_LOCAL else "国标配套"
        )
        statement = (
            f"核查依据[{idx}][{role_prefix}]：依据《{cand.standard_code}》第{cand.clause_code}条"
            f"（版本{cand.version_tag}，适用辖区{jurisdiction_note}），{excerpt}"
        )
        sentences.append(
            MemoSentence(
                sentence_index=idx,
                statement_text=statement,
                cited_clause_id=cand.clause_id,
                quoted_excerpt=excerpt,
                span_char_start=char_start,
                span_char_end=char_end,
                span_byte_start=byte_start,
                span_byte_end=byte_end,
                standard_code=cand.standard_code,
                clause_code=cand.clause_code,
                standard_family=family,
                citation_role=citation_role,
                jurisdiction_note=jurisdiction_note,
            )
        )
    return tuple(sentences)


def build_governance_notes(memo_sentences: tuple[MemoSentence, ...]) -> tuple[bool, str, str]:
    """Build dual-standard governance summary explaining what GB and local rules each cover."""
    national = [s for s in memo_sentences if s.standard_family == STANDARD_FAMILY_NATIONAL]
    local = [s for s in memo_sentences if s.standard_family == STANDARD_FAMILY_LOCAL]
    dual_applied = bool(national and local)

    if national:
        national_codes = "、".join(dict.fromkeys(f"《{s.standard_code}》" for s in national))
        national_note = (
            f"国标{national_codes}为主引文，规定统一审查的强制性基线要求，全域辖区适用，作为验收判定的首位依据。"
        )
    else:
        national_note = ""

    if local:
        local_parts = "；".join(
            f"《{s.standard_code}》第{s.clause_code}条（辖区{s.jurisdiction_note}）规定本地验收例外与补充细则"
            for s in local
        )
        local_note = f"地标/辖区细则为补充引文：{local_parts}；与国标不冲突时并行适用，冲突项按标准体系与辖区隔离。"
    else:
        local_note = ""

    return dual_applied, national_note, local_note


def audit_memo_sentences(
    memo_sentences: tuple[MemoSentence, ...],
    active_clauses: tuple[dict[str, Any], ...],
    all_clauses: tuple[dict[str, Any], ...] = (),
    abstained: bool = False,
    abstain_reason: str = "",
) -> GroundingAuditResult:
    """Verify each memo sentence cites an active clause with exact character and byte span parity."""
    if abstained:
        return GroundingAuditResult(
            verdict="GROUNDED_ABSTAINED",
            grounded_pass=True,
            total_sentences=0,
            grounded_count=0,
            ungrounded_count=0,
            revoked_citation_count=0,
            memo_sentences=(),
            details=(),
            reason_code=abstain_reason or REASON_OK,
        )

    active_map = {c["clause_id"]: c for c in active_clauses if c.get("status") == "ACTIVE"}
    all_map = {c["clause_id"]: c for c in all_clauses} if all_clauses else dict(active_map)

    details: list[SentenceAuditDetail] = []
    grounded_count = 0
    ungrounded_count = 0
    revoked_count = 0

    for sent in memo_sentences:
        cid = sent.cited_clause_id
        if cid not in active_map:
            known = all_map.get(cid)
            is_revoked = known is not None and known.get("status") in {"REVOKED", "SUPERSEDED"}
            if is_revoked or cid in all_map:
                revoked_count += 1
                reason = REASON_REVOKED_CITED
            else:
                reason = "GROUNDING_UNKNOWN_CLAUSE"
            ungrounded_count += 1
            details.append(
                SentenceAuditDetail(
                    sentence_index=sent.sentence_index,
                    cited_clause_id=cid,
                    grounded=False,
                    is_revoked_citation=is_revoked or (cid in all_map),
                    span_exact_match=False,
                    reason_code=reason,
                )
            )
            continue

        clause_text = active_map[cid]["raw_text"]
        clause_bytes = clause_text.encode("utf-8")
        char_slice = clause_text[sent.span_char_start : sent.span_char_end]

        byte_valid = (
            0 <= sent.span_byte_start < sent.span_byte_end <= len(clause_bytes)
            and sent.span_char_start >= 0
            and sent.span_char_end <= len(clause_text)
        )
        byte_slice = ""
        if byte_valid:
            try:
                byte_slice = clause_bytes[sent.span_byte_start : sent.span_byte_end].decode("utf-8")
            except UnicodeDecodeError:
                byte_valid = False

        exact_match = (
            bool(sent.quoted_excerpt)
            and byte_valid
            and char_slice == sent.quoted_excerpt
            and byte_slice == sent.quoted_excerpt
        )

        if exact_match:
            grounded_count += 1
            details.append(
                SentenceAuditDetail(
                    sentence_index=sent.sentence_index,
                    cited_clause_id=cid,
                    grounded=True,
                    is_revoked_citation=False,
                    span_exact_match=True,
                    reason_code=REASON_OK,
                )
            )
        else:
            ungrounded_count += 1
            details.append(
                SentenceAuditDetail(
                    sentence_index=sent.sentence_index,
                    cited_clause_id=cid,
                    grounded=False,
                    is_revoked_citation=False,
                    span_exact_match=False,
                    reason_code=REASON_SPAN_MISMATCH,
                )
            )

    if not memo_sentences:
        return GroundingAuditResult(
            verdict="GROUNDED_EMPTY",
            grounded_pass=False,
            total_sentences=0,
            grounded_count=0,
            ungrounded_count=0,
            revoked_citation_count=0,
            memo_sentences=(),
            details=(),
            reason_code=REASON_SPAN_MISMATCH,
        )

    passed = ungrounded_count == 0 and revoked_count == 0
    verdict = "GROUNDED_PASS" if passed else ("GROUNDED_REVOKED_REJECTED" if revoked_count > 0 else "GROUNDED_SPAN_FAILED")
    reason_code = REASON_OK if passed else (REASON_REVOKED_CITED if revoked_count > 0 else REASON_SPAN_MISMATCH)

    primary_citation_id = next(
        (s.cited_clause_id for s in memo_sentences if s.citation_role == "PRIMARY"),
        "",
    ) or memo_sentences[0].cited_clause_id
    dual_applied, national_note, local_note = build_governance_notes(memo_sentences)

    return GroundingAuditResult(
        verdict=verdict,
        grounded_pass=passed,
        total_sentences=len(memo_sentences),
        grounded_count=grounded_count,
        ungrounded_count=ungrounded_count,
        revoked_citation_count=revoked_count,
        memo_sentences=memo_sentences,
        details=tuple(details),
        primary_citation_id=primary_citation_id,
        dual_standard_applied=dual_applied,
        national_governance_note=national_note,
        local_governance_note=local_note,
        reason_code=reason_code,
    )
