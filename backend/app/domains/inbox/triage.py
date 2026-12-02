import re
from typing import Protocol

from backend.app.core.config import get_settings
from backend.app.domains.inbox.models import EventCategory
from backend.app.domains.inbox.schemas import TriageResult, UnifiedEventIngest

ACADEMIC_KEYWORDS: tuple[str, ...] = (
    "exam",
    "quiz",
    "deadline",
    "class canceled",
    "class cancelled",
    "assignment",
    "midterm",
    "final exam",
    "retake",
    "makeup class",
)

JOB_KEYWORDS: tuple[str, ...] = (
    "interview",
    "internship",
    "offer",
    "shortlisted",
    "assessment",
)

HIGH_PRIORITY_DOMAINS: tuple[str, ...] = ("@diu.edu.bd",)


def _contains_keyword(text: str, keywords: tuple[str, ...]) -> str | None:
    """Return the first matching whole-word/phrase keyword in lowercase text, or None."""
    lowered = text.lower()
    for kw in keywords:
        if re.search(rf"\b{re.escape(kw)}\b", lowered):
            return kw
    return None


def apply_stage1_rules(event: UnifiedEventIngest) -> TriageResult | None:
    """Apply deterministic Stage 1 rules; return TriageResult if matched, else None."""
    combined_text = " ".join(
        part for part in (event.subject_or_chat, event.body_preview) if part
    )
    sender_handle = (event.sender_handle or "").lower()

    is_diu_sender = any(domain in sender_handle for domain in HIGH_PRIORITY_DOMAINS)
    academic_kw = _contains_keyword(combined_text, ACADEMIC_KEYWORDS)
    job_kw = _contains_keyword(combined_text, JOB_KEYWORDS)

    if job_kw is not None:
        score = 88 if job_kw in ("interview", "offer") else 80
        return TriageResult(
            category=EventCategory.JOB_OPPORTUNITY,
            urgency_score=score,
            action_required=True,
            reason=f"Stage 1 job keyword match: {job_kw}",
        )

    if academic_kw is not None and is_diu_sender:
        return TriageResult(
            category=EventCategory.ACADEMIC,
            urgency_score=90,
            action_required=True,
            reason=f"Stage 1 DIU domain + academic keyword match: {academic_kw}",
        )

    if academic_kw is not None:
        return TriageResult(
            category=EventCategory.ACADEMIC,
            urgency_score=82,
            action_required=True,
            reason=f"Stage 1 academic keyword match: {academic_kw}",
        )

    if is_diu_sender:
        return TriageResult(
            category=EventCategory.ACADEMIC,
            urgency_score=78,
            action_required=True,
            reason="Stage 1 DIU sender domain match",
        )

    return None


class TriageClassifier(Protocol):
    """Protocol for Stage 2 LLM classification of ambiguous inbox events."""

    def classify(self, event: UnifiedEventIngest) -> TriageResult:
        """Classify an event into category, urgency_score (1-100), and action_required."""
        ...


class GeminiTriageClassifier:
    """Gemini-backed Stage 2 triage classifier using google-genai."""

    def __init__(self, api_key: str | None = None, model: str = "gemini-2.5-flash") -> None:
        settings = get_settings()
        self._api_key = api_key or settings.GEMINI_API_KEY
        self._model = model

    def classify(self, event: UnifiedEventIngest) -> TriageResult:
        """Classify an ambiguous message using Gemini structured JSON output."""
        if not self._api_key:
            raise RuntimeError("GEMINI_API_KEY is not configured")

        from google import genai
        from google.genai import types

        client = genai.Client(api_key=self._api_key)
        prompt = (
            "Classify this incoming message for a university CS student and job seeker.\n"
            "Return strict JSON with category (academic, job_opportunity, urgent_personal, "
            "social, low_priority), urgency_score (1-100), and action_required (boolean).\n"
            f"Source Type: {event.source_type}\n"
            f"Sender: {event.sender_name} ({event.sender_handle or 'unknown'})\n"
            f"Subject/Chat: {event.subject_or_chat or ''}\n"
            f"Body Preview: {event.body_preview}"
        )
        response = client.models.generate_content(
            model=self._model,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=TriageResult,
            ),
        )
        if not response.text:
            raise RuntimeError("Gemini returned an empty triage response")
        return TriageResult.model_validate_json(response.text)


def triage_event(
    event: UnifiedEventIngest,
    classifier: TriageClassifier | None = None,
) -> TriageResult:
    """Run the 2-stage triage engine: deterministic Stage 1 rules, then Stage 2 classifier."""
    stage1_result = apply_stage1_rules(event)
    if stage1_result is not None:
        return stage1_result

    active_classifier = classifier if classifier is not None else GeminiTriageClassifier()
    try:
        return active_classifier.classify(event)
    except RuntimeError:
        return TriageResult(
            category=EventCategory.LOW_PRIORITY,
            urgency_score=30,
            action_required=False,
            reason="Stage 2 fallback (LLM unconfigured)",
        )
