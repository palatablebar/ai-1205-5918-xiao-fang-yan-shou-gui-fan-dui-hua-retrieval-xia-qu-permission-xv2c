"""Half-open interval [eff_from, eff_to) resolution, overlap detection, and config-bound timeline cache."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
from typing import Any

from ..core import (
    ConfigHashMismatchError,
    OverlapRevisionError,
    classify_standard_family,
    jurisdiction_scopes_overlap,
)
from .contracts import OverlapConflict, RevisionFilterResult, RevisionLineageNode


def parse_utc_timestamp(ts_str: str) -> datetime:
    """Parse ISO-8601 timestamp (Z or explicit offset) into UTC datetime."""
    cleaned = ts_str.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def is_in_half_open_window(eff_from: str, eff_to: str | None, query_time: str) -> bool:
    """Check half-open interval membership: eff_from <= query_time < eff_to."""
    q_dt = parse_utc_timestamp(query_time)
    start_dt = parse_utc_timestamp(eff_from)
    if q_dt < start_dt:
        return False
    if eff_to is not None:
        end_dt = parse_utc_timestamp(eff_to)
        if q_dt >= end_dt:
            return False
    return True


def intervals_overlap(
    from_a: str,
    to_a: str | None,
    from_b: str,
    to_b: str | None,
) -> bool:
    """Return True if two half-open intervals [from_a, to_a) and [from_b, to_b) overlap."""
    a_start = parse_utc_timestamp(from_a)
    b_start = parse_utc_timestamp(from_b)
    a_end = parse_utc_timestamp(to_a) if to_a is not None else None
    b_end = parse_utc_timestamp(to_b) if to_b is not None else None

    if a_end is not None and a_end <= a_start:
        return False
    if b_end is not None and b_end <= b_start:
        return False

    latest_start = max(a_start, b_start)
    if a_end is None and b_end is None:
        return True
    if a_end is None:
        return latest_start < b_end  # type: ignore[operator]
    if b_end is None:
        return latest_start < a_end
    return latest_start < min(a_end, b_end)


def detect_overlap_conflicts(clauses: tuple[dict[str, Any], ...] | list[dict[str, Any]]) -> list[OverlapConflict]:
    """Detect overlapping effective windows among versions sharing the same clause_code.

    Overlaps are partitioned by standard-system family (national GB vs local) and
    applicable jurisdiction. Two same-code versions only constitute a hard
    conflict when they belong to the same standard family AND their jurisdiction
    scopes intersect. Otherwise the overlap is reported but flagged
    ``is_conflict=False`` so each version remains recallable in its own system /
    jurisdiction instead of being mutually isolated.
    """
    by_code: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for clause in clauses:
        if clause.get("status") == "REVOKED":
            continue
        by_code[clause["clause_code"]].append(clause)

    conflicts: list[OverlapConflict] = []
    for code, versions in sorted(by_code.items()):
        ordered = sorted(versions, key=lambda c: parse_utc_timestamp(c["eff_from"]))
        for idx in range(len(ordered)):
            for jdx in range(idx + 1, len(ordered)):
                va = ordered[idx]
                vb = ordered[jdx]
                if not intervals_overlap(va["eff_from"], va.get("eff_to"), vb["eff_from"], vb.get("eff_to")):
                    continue
                family_a = classify_standard_family(va.get("standard_code", ""))
                family_b = classify_standard_family(vb.get("standard_code", ""))
                same_family = family_a == family_b
                juris_overlap = jurisdiction_scopes_overlap(va, vb)
                is_hard_conflict = same_family and juris_overlap
                conflicts.append(
                    OverlapConflict(
                        clause_code=code,
                        clause_id_a=va["clause_id"],
                        clause_id_b=vb["clause_id"],
                        interval_a=f"[{va['eff_from']}, {va.get('eff_to') or 'inf'})",
                        interval_b=f"[{vb['eff_from']}, {vb.get('eff_to') or 'inf'})",
                        standard_family_a=family_a,
                        standard_family_b=family_b,
                        same_standard_family=same_family,
                        jurisdiction_overlap=juris_overlap,
                        is_conflict=is_hard_conflict,
                    )
                )
    return conflicts


class ConfigBoundTimelineCache:
    """Caches clause revision timeline keyed by corpus config_hash."""

    def __init__(self) -> None:
        self.cached_config_hash: str = ""
        self.cached_clauses: tuple[dict[str, Any], ...] = ()
        self.invalidations: int = 0

    def is_valid_for(self, active_hash: str) -> bool:
        return bool(self.cached_config_hash) and self.cached_config_hash == active_hash

    def invalidate(self) -> None:
        self.cached_config_hash = ""
        self.cached_clauses = ()
        self.invalidations += 1

    def refresh(self, config_hash: str, clauses: list[dict[str, Any]]) -> None:
        self.cached_config_hash = config_hash
        self.cached_clauses = tuple(clauses)


def resolve_active_revisions(
    clauses: tuple[dict[str, Any], ...],
    query_time: str,
    active_config_hash: str,
    expected_config_hash: str = "",
    strict_overlap: bool = False,
    allowed_clause_ids: tuple[str, ...] | None = None,
) -> RevisionFilterResult:
    """Filter clauses by half-open interval [eff_from, eff_to) and active status, flagging overlaps."""
    if expected_config_hash and active_config_hash and expected_config_hash != active_config_hash:
        raise ConfigHashMismatchError(expected_config_hash, active_config_hash)

    conflicts = detect_overlap_conflicts(clauses)
    hard_conflicts = [c for c in conflicts if c.is_conflict]
    if strict_overlap and hard_conflicts:
        first = hard_conflicts[0]
        raise OverlapRevisionError(
            f"Overlapping effective intervals for clause_code {first.clause_code}: "
            f"{first.clause_id_a} {first.interval_a} vs {first.clause_id_b} {first.interval_b}"
        )

    allowed_set = set(allowed_clause_ids) if allowed_clause_ids is not None else None
    # Only same-family + same-jurisdiction overlaps isolate clauses; overlaps
    # isolated across standard systems or disjoint jurisdictions stay recallable.
    conflicted_ids = {c.clause_id_a for c in hard_conflicts} | {c.clause_id_b for c in hard_conflicts}
    isolated_overlap_ids = tuple(
        sorted(
            {
                cid
                for conflict in conflicts
                if not conflict.is_conflict
                for cid in (conflict.clause_id_a, conflict.clause_id_b)
            }
        )
    )
    active_rows: list[dict[str, Any]] = []
    active_ids: list[str] = []
    excluded_ids: list[str] = []
    lineage: list[RevisionLineageNode] = []

    for clause in clauses:
        cid = clause["clause_id"]
        if allowed_set is not None and cid not in allowed_set:
            continue
        status = clause.get("status", "ACTIVE")
        in_window = is_in_half_open_window(clause["eff_from"], clause.get("eff_to"), query_time)

        if status == "REVOKED":
            effective = False
            reason = "REVOKED_CLAUSE"
        elif not in_window:
            effective = False
            reason = "SUPERSEDED_OUT_OF_WINDOW" if status == "SUPERSEDED" else "OUTSIDE_HALF_OPEN_WINDOW"
        elif cid in conflicted_ids:
            effective = False
            reason = "ISOLATED_OVERLAP_CONFLICT"
        else:
            effective = True
            reason = ""

        lineage.append(
            RevisionLineageNode(
                clause_id=cid,
                clause_code=clause["clause_code"],
                standard_code=clause["standard_code"],
                version_tag=clause["version_tag"],
                status=status,
                eff_from=clause["eff_from"],
                eff_to=clause.get("eff_to"),
                supersedes_id=clause.get("supersedes_id"),
                effective_at_query=effective,
                exclusion_reason=reason,
            )
        )

        if effective:
            active_rows.append(clause)
            active_ids.append(cid)
        else:
            excluded_ids.append(cid)

    return RevisionFilterResult(
        query_time=query_time,
        config_hash=active_config_hash,
        active_clauses=tuple(active_rows),
        active_clause_ids=tuple(active_ids),
        revoked_or_expired_ids=tuple(excluded_ids),
        lineage=tuple(lineage),
        overlap_conflicts=tuple(conflicts),
        isolated_overlap_ids=isolated_overlap_ids,
        reason_code="REVISION_INTERVAL_OVERLAP" if hard_conflicts else "OK",
    )
