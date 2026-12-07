"""Standard-system family classification and jurisdiction scope overlap helpers.

Shared by the ACL pruner, revision chain, and grounding auditor so that national
(GB) vs local (DB / provincial / brigade) standards are classified identically
across subsystems.
"""

from __future__ import annotations

from typing import Any

STANDARD_FAMILY_NATIONAL = "NATIONAL"
STANDARD_FAMILY_LOCAL = "LOCAL"

WILDCARD_SCOPE = "*"


def classify_standard_family(standard_code: str) -> str:
    """Classify a standard code into the national (GB) or local standard family.

    National standards carry the ``GB`` / ``GB/T`` prefix (e.g. ``GB 55037-2022``).
    Everything else (local DB standards, provincial/brigade detail rules such as
    ``HZ-XF-2025`` or ``ZJ-SEC-2025``) belongs to the local family.
    """
    normalized = (standard_code or "").strip().upper().replace(" ", "")
    if normalized.startswith("GB"):
        return STANDARD_FAMILY_NATIONAL
    return STANDARD_FAMILY_LOCAL


def scopes_overlap(scope_a: str, scope_b: str) -> bool:
    """Return True if two single-dimension jurisdiction scopes intersect.

    ``*`` means the whole dimension and therefore overlaps every concrete scope;
    two concrete scopes overlap only when they name the same unit.
    """
    a = scope_a or WILDCARD_SCOPE
    b = scope_b or WILDCARD_SCOPE
    if a == WILDCARD_SCOPE or b == WILDCARD_SCOPE:
        return True
    return a == b


def clause_jurisdiction_scopes(clause: dict[str, Any]) -> tuple[str, str]:
    """Extract (brigade_scope, battalion_scope) with wildcard defaults."""
    return (
        str(clause.get("brigade_scope") or WILDCARD_SCOPE),
        str(clause.get("battalion_scope") or WILDCARD_SCOPE),
    )


def jurisdiction_scopes_overlap(clause_a: dict[str, Any], clause_b: dict[str, Any]) -> bool:
    """Return True if two clauses share any applicable jurisdiction unit.

    Applicable jurisdictions are isolated only when BOTH the brigade and the
    battalion dimensions are disjoint. A wildcard on either side means the
    clause applies jurisdiction-wide on that dimension.
    """
    brigade_a, battalion_a = clause_jurisdiction_scopes(clause_a)
    brigade_b, battalion_b = clause_jurisdiction_scopes(clause_b)
    return scopes_overlap(brigade_a, brigade_b) and scopes_overlap(battalion_a, battalion_b)


def same_standard_family(clause_a: dict[str, Any], clause_b: dict[str, Any]) -> bool:
    """Return True when two clauses belong to the same standard-system family."""
    family_a = classify_standard_family(clause_a.get("standard_code", ""))
    family_b = classify_standard_family(clause_b.get("standard_code", ""))
    return family_a == family_b


def describe_jurisdiction_scope(brigade_scope: str, battalion_scope: str) -> str:
    """Human-readable jurisdiction description for verification memo governance notes."""
    brigade = "全域支队" if brigade_scope == WILDCARD_SCOPE else brigade_scope
    battalion = "全域大队" if battalion_scope == WILDCARD_SCOPE else battalion_scope
    return f"{brigade}/{battalion}"
