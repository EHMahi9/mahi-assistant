from typing import Protocol

from backend.app.core.config import get_settings
from backend.app.domains.jobs.models import JobListing, UserProfile
from backend.app.domains.jobs.schemas import GeneratedPacketPayload


class ApplicationPacketGenerator(Protocol):
    """Protocol for generating tailored, fact-grounded application packets."""

    def generate(self, profile: UserProfile, job: JobListing) -> GeneratedPacketPayload:
        """Generate tailored resume, cover letter, screening answers, and missing-info flags."""
        ...


class GeminiPacketGenerator:
    """Gemini-backed application packet generator with strict anti-hallucination constraints."""

    def __init__(self, api_key: str | None = None, model: str = "gemini-2.5-flash") -> None:
        settings = get_settings()
        self._api_key = api_key or settings.GEMINI_API_KEY
        self._model = model

    def generate(self, profile: UserProfile, job: JobListing) -> GeneratedPacketPayload:
        """Generate structured application materials strictly grounded in UserProfile."""
        if not self._api_key:
            raise RuntimeError("GEMINI_API_KEY is not configured")

        from google import genai
        from google.genai import types

        client = genai.Client(api_key=self._api_key)
        prompt = (
            "You are generating an application packet for a software engineering candidate.\n"
            "STRICT ANTI-HALLUCINATION RULES:\n"
            "1. Only select, reorder, and phrase VERIFIED facts from the UserProfile below.\n"
            "2. NEVER invent metrics, employers, degrees, dates, projects, or skills.\n"
            "3. Follow the candidate's voice_style_guide strictly.\n"
            "4. If the job requires information not present in UserProfile (e.g. visa status, "
            "salary expectation, years of a missing skill, security clearance), DO NOT GUESS — "
            "add each missing question/field to `missing_info_flags`.\n\n"
            f"=== USER PROFILE (VERIFIED SOURCE OF TRUTH) ===\n"
            f"Full Name: {profile.full_name}\n"
            f"Headline: {profile.headline}\n"
            f"Education JSON: {profile.education_json}\n"
            f"Projects JSON: {profile.projects_json}\n"
            f"Skills Summary JSON: {profile.skills_summary_json}\n"
            f"Links JSON: {profile.links_json}\n"
            f"Voice Style Guide: {profile.voice_style_guide}\n\n"
            f"=== TARGET JOB ===\n"
            f"Title: {job.title}\n"
            f"Company: {job.company}\n"
            f"Location/Mode: {job.location_or_mode} (Remote: {job.is_remote})\n"
            f"Required Skills JSON: {job.required_skills_json}\n"
            f"Missing Skills JSON: {job.missing_skills_json}\n"
            f"Description:\n{job.description_text or 'N/A'}\n"
        )
        response = client.models.generate_content(
            model=self._model,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=GeneratedPacketPayload,
            ),
        )
        if not response.text:
            raise RuntimeError("Gemini returned an empty application packet response")
        return GeneratedPacketPayload.model_validate_json(response.text)
