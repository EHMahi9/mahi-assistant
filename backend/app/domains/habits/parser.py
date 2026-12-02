from datetime import datetime
from typing import Protocol

from backend.app.core.config import get_settings
from backend.app.domains.habits.schemas import ParsedCheckIn


class CheckInParser(Protocol):
    """Protocol for parsing natural-language check-in replies into structured data."""

    def parse(self, text: str, reference_time_local: datetime) -> ParsedCheckIn:
        """Parse casual user text into structured meals, activities, and next action."""
        ...


class GeminiCheckInParser:
    """Gemini-backed structured parser using google-genai."""

    def __init__(self, api_key: str | None = None, model: str = "gemini-2.5-flash") -> None:
        settings = get_settings()
        self._api_key = api_key or settings.GEMINI_API_KEY
        self._model = model

    def parse(self, text: str, reference_time_local: datetime) -> ParsedCheckIn:
        """Extract meals, activities, and a recommended next action using Gemini."""
        if not self._api_key:
            raise RuntimeError("GEMINI_API_KEY is not configured")

        from google import genai
        from google.genai import types

        client = genai.Client(api_key=self._api_key)
        prompt = (
            "Extract any meals/drinks and activities from the user's check-in reply, "
            "and suggest one concise, actionable recommended_next_action.\n"
            f"Current local time (Asia/Dhaka): {reference_time_local.isoformat()}\n"
            f"User reply: {text}"
        )
        response = client.models.generate_content(
            model=self._model,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=ParsedCheckIn,
            ),
        )
        if not response.text:
            raise RuntimeError("Gemini returned an empty response")
        return ParsedCheckIn.model_validate_json(response.text)


def get_checkin_parser() -> CheckInParser:
    """Dependency provider returning the default Gemini check-in parser."""
    return GeminiCheckInParser()
