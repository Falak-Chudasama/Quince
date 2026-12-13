"""
RTSI Task-Completion Verification & Outcome Classification.

Separates browser action execution status from actual task completion by
deriving acceptance criteria from the user goal and validating postconditions
against fresh page observations and recorded evidence.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any
from urllib.parse import urlparse

from quince_mcp.rtsi.render import sanitize_untrusted_inline

_STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "into", "onto",
    "open", "find", "search", "look", "check", "get", "what", "which",
    "chrome", "browser", "page", "site", "website", "tab", "please",
    "latest", "stable", "version", "price", "specs", "about", "current",
    "there", "here", "then", "also", "only", "make", "sure",
}

_BLOCKED_URL_SCHEMES = (
    "javascript:",
    "data:",
    "vbscript:",
    "chrome:",
    "chrome-extension:",
    "edge:",
    "view-source:",
    "devtools:",
)

_SITE_HINTS = (
    "amazon", "google", "youtube", "wikipedia", "github", "pypi", "npm",
    "reddit", "linkedin", "flipkart", "ebay", "stackoverflow",
)

_BLOCKED_REASON_RE = re.compile(
    r"\b(captcha|login|log in|sign in|2fa|otp|blocked|declined|denied|unauthorized|forbidden|paused)\b",
    re.IGNORECASE,
)


def validate_browser_url(url: str) -> tuple[bool, str]:
    """Reject unsafe or internal-browser URL schemes before dispatching to extension."""
    raw = str(url or "").strip()
    if not raw:
        return False, "Empty URL is not allowed."
    lower = raw.lower()
    for scheme in _BLOCKED_URL_SCHEMES:
        if lower.startswith(scheme):
            return False, f"Blocked dangerous or restricted URL scheme: {scheme}"
    if "://" in raw:
        parsed = urlparse(raw)
        if parsed.scheme.lower() not in ("http", "https", "file"):
            return False, f"Unsupported URL scheme: {parsed.scheme}"
    return True, ""


@dataclass
class TaskAcceptanceCriteria:
    goal: str = ""
    requires_navigation_or_open: bool = False
    requires_search_or_results: bool = False
    requires_extraction: bool = False
    requires_mutation_or_submission: bool = False
    target_url_hint: str = ""
    target_terms: list[str] = field(default_factory=list)


def compile_task_criteria(goal: str) -> TaskAcceptanceCriteria:
    """Extract deterministic programmatic acceptance criteria from a user goal."""
    clean = str(goal or "").strip()
    lower = clean.lower()

    domain_match = re.search(r"(?:https?://)?(?:www\.)?((?:[a-z0-9-]+\.)+[a-z]{2,})\b", lower)
    target_url_hint = ""
    if domain_match:
        target_url_hint = domain_match.group(1)
    else:
        for hint in _SITE_HINTS:
            if re.search(rf"\b{re.escape(hint)}\b", lower):
                target_url_hint = hint
                break

    raw_tokens = re.findall(r"[a-z0-9]{2,}", lower)
    target_terms: list[str] = []
    for tok in raw_tokens:
        if tok in _STOPWORDS or tok == target_url_hint:
            continue
        if tok not in target_terms:
            target_terms.append(tok)
        if len(target_terms) >= 8:
            break

    requires_open = bool(re.search(r"\b(open|go to|navigate|visit|launch|load)\b", lower))
    requires_search = bool(re.search(r"\b(search|find|look up|lookup|query|results)\b", lower))
    requires_extract = bool(
        re.search(r"\b(extract|version|latest|stable|release|price|cost|specs|amount|due date|compare|how much|what is)\b", lower)
    )
    requires_mutation = bool(
        re.search(r"\b(submit|fill|send|buy|order|purchase|checkout|apply|book|reserve|subscribe|select|filter|sort|check|click|close|dismiss)\b", lower)
    )

    return TaskAcceptanceCriteria(
        goal=clean,
        requires_navigation_or_open=requires_open,
        requires_search_or_results=requires_search,
        requires_extraction=requires_extract,
        requires_mutation_or_submission=requires_mutation,
        target_url_hint=target_url_hint,
        target_terms=target_terms,
    )


@dataclass
class VerificationReport:
    passed: bool
    error_code: str = ""
    reason: str = ""
    checks_passed: list[str] = field(default_factory=list)
    checks_failed: list[str] = field(default_factory=list)
    evidence_urls: list[str] = field(default_factory=list)
    evidence_excerpts: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def verify_task_completion(
    session: Any,
    summary: str,
    final_url: str,
    final_title: str,
    final_text: str,
) -> VerificationReport:
    """
    Verify genuine task completion against criteria, actions taken, and
    fresh observation evidence.
    """
    criteria: TaskAcceptanceCriteria = getattr(session, "criteria", None) or compile_task_criteria(getattr(session, "goal", ""))
    checks_passed: list[str] = []
    checks_failed: list[str] = []

    evidence_entries = list(getattr(session, "observed_evidence", []) or [])
    evidence_urls: list[str] = []
    for item in evidence_entries:
        u = str(item.get("url", "") or "").strip()
        if u and u not in evidence_urls:
            evidence_urls.append(u)
    clean_final_url = str(final_url or "").strip()
    if clean_final_url and clean_final_url not in evidence_urls:
        evidence_urls.append(clean_final_url)

    excerpts: list[str] = []
    if final_text:
        excerpts.append(sanitize_untrusted_inline(final_text, 240))
    for item in evidence_entries[-3:]:
        ex = sanitize_untrusted_inline(item.get("excerpt", ""), 200)
        if ex and ex not in excerpts:
            excerpts.append(ex)

    # 1. Unsubmitted search/form guard
    if getattr(session, "unsubmitted_search", False):
        goal_text = " ".join([
            criteria.goal,
            summary,
            session.last_action.ref_desc if getattr(session, "last_action", None) else "",
        ]).lower()
        is_search_intent = (
            any(kw in goal_text for kw in ("search", "find", "look up", "lookup", "check", "results", "query"))
            or getattr(session, "last_target_role", None) == "searchbox"
            or not criteria.goal
        )
        if is_search_intent:
            checks_failed.append("unsubmitted_input")
            return VerificationReport(
                passed=False,
                error_code="premature_exit_blocked",
                reason="You typed into the search field but haven't submitted it or seen results yet. Call key('Enter') or click the submit button.",
                checks_passed=checks_passed,
                checks_failed=checks_failed,
                evidence_urls=evidence_urls,
                evidence_excerpts=excerpts,
            )

    # 2. Declined confirmation guard without recovery
    declined_after_last_success = int(getattr(session, "declined_count", 0) or 0) > 0 and int(getattr(session, "successful_mutations", 0) or 0) == 0
    if declined_after_last_success:
        checks_failed.append("declined_action_unresolved")
        return VerificationReport(
            passed=False,
            error_code="verification_failed",
            reason="A required action was declined by the user and no alternative completed the task. Use unsuccessful-termination instead.",
            checks_passed=checks_passed,
            checks_failed=checks_failed,
            evidence_urls=evidence_urls,
            evidence_excerpts=excerpts,
        )

    # 3. Goal-level postcondition checks (when a goal is set)
    if criteria.goal:
        successful_mutations = int(getattr(session, "successful_mutations", 0) or 0)
        read_actions = int(getattr(session, "read_actions", 0) or 0)
        tab_navigated = bool(getattr(session, "tab_navigated", False))

        # 3a. Must have performed at least some verified work matching intent
        needs_work = (
            criteria.requires_navigation_or_open
            or criteria.requires_search_or_results
            or criteria.requires_mutation_or_submission
        )
        if needs_work and successful_mutations == 0 and not tab_navigated:
            checks_failed.append("no_verified_progress")
            return VerificationReport(
                passed=False,
                error_code="verification_failed",
                reason="No browser navigation or effective action succeeded yet. Execute the required step and observe its outcome before terminating.",
                checks_passed=checks_passed,
                checks_failed=checks_failed,
                evidence_urls=evidence_urls,
                evidence_excerpts=excerpts,
            )
        checks_passed.append("progress_recorded")

        # 3b. Target site check
        if criteria.target_url_hint:
            all_urls = " ".join(evidence_urls).lower()
            if criteria.target_url_hint not in all_urls:
                checks_failed.append("target_site_not_reached")
                return VerificationReport(
                    passed=False,
                    error_code="verification_failed",
                    reason=f"Target site matching '{criteria.target_url_hint}' has not been loaded yet (current URL: {clean_final_url or 'none'}).",
                    checks_passed=checks_passed,
                    checks_failed=checks_failed,
                    evidence_urls=evidence_urls,
                    evidence_excerpts=excerpts,
                )
            checks_passed.append("target_site_reached")

        # 3c. Search / extraction evidence check
        corpus = " ".join(
            [clean_final_url, final_title or "", final_text or ""]
            + [str(item.get("excerpt", "")) for item in evidence_entries]
        ).lower()

        if criteria.requires_search_or_results or criteria.requires_extraction:
            parsed_url = urlparse(clean_final_url) if clean_final_url else None
            on_root_without_query = bool(
                parsed_url
                and parsed_url.path in ("", "/")
                and not parsed_url.query
                and not parsed_url.fragment
            )
            term_hits = [t for t in criteria.target_terms if t in corpus]
            has_content_or_read = bool(final_text.strip() or evidence_entries or read_actions > 0)

            if criteria.requires_search_or_results and not getattr(session, "search_submitted", False):
                # Allow search results if either navigation moved off root OR target terms appear on page
                if on_root_without_query and not term_hits and successful_mutations == 0:
                    checks_failed.append("search_not_executed")
                    return VerificationReport(
                        passed=False,
                        error_code="verification_failed",
                        reason="Search/lookup results have not been verified in any observation yet. Perform the search and inspect the results page.",
                        checks_passed=checks_passed,
                        checks_failed=checks_failed,
                        evidence_urls=evidence_urls,
                        evidence_excerpts=excerpts,
                    )

            if criteria.requires_extraction and not has_content_or_read and not summary:
                checks_failed.append("missing_extraction_evidence")
                return VerificationReport(
                    passed=False,
                    error_code="verification_failed",
                    reason="No page observation or extracted evidence was recorded to support completion.",
                    checks_passed=checks_passed,
                    checks_failed=checks_failed,
                    evidence_urls=evidence_urls,
                    evidence_excerpts=excerpts,
                )

            if criteria.requires_extraction and criteria.target_terms and has_content_or_read:
                # If fresh observation text was returned and has zero overlap with goal entities AND URL is still root landing,
                # prompt agent to inspect/navigate first rather than fabricating an answer.
                if on_root_without_query and not term_hits and not getattr(session, "search_submitted", False) and read_actions == 0:
                    checks_failed.append("missing_extraction_postcondition")
                    return VerificationReport(
                        passed=False,
                        error_code="verification_failed",
                        reason="Current observation does not contain target information yet. Navigate, search, or read page text before claiming completion.",
                        checks_passed=checks_passed,
                        checks_failed=checks_failed,
                        evidence_urls=evidence_urls,
                        evidence_excerpts=excerpts,
                    )

            checks_passed.append("evidence_checked")

    if not summary and criteria.goal:
        checks_failed.append("empty_summary")
        return VerificationReport(
            passed=False,
            error_code="verification_failed",
            reason="result_summary cannot be empty when reporting task completion.",
            checks_passed=checks_passed,
            checks_failed=checks_failed,
            evidence_urls=evidence_urls,
            evidence_excerpts=excerpts,
        )

    checks_passed.append("summary_present")
    return VerificationReport(
        passed=True,
        checks_passed=checks_passed,
        checks_failed=checks_failed,
        evidence_urls=evidence_urls,
        evidence_excerpts=excerpts,
    )


def classify_termination_outcome(
    *,
    is_success: bool,
    reason: str,
    report: VerificationReport,
    session: Any,
) -> tuple[str, str]:
    """
    Map termination outcome to legacy `status` ("success" | "failed") and
    explicit `completion_status` ("completed" | "partially_completed" | "blocked" | "failed").
    """
    if is_success and report.passed:
        return "success", "completed"

    has_partial = bool(
        int(getattr(session, "successful_mutations", 0) or 0) > 0
        or bool(getattr(session, "observed_evidence", None))
        or bool(getattr(session, "tab_navigated", False))
    )

    if not is_success:
        if _BLOCKED_REASON_RE.search(reason or "") or int(getattr(session, "declined_count", 0) or 0) > 0:
            return "failed", "blocked"
        if has_partial:
            return "failed", "partially_completed"
        return "failed", "failed"

    # Successful-termination rejected even after verification retries
    return "failed", "partially_completed" if has_partial else "failed"
