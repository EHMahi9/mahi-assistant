from enum import StrEnum

from backend.app.core.config import get_settings


class TrustLevel(StrEnum):
    """Provenance trust classification for content and action contexts."""

    TRUSTED_USER = "trusted_user"
    UNTRUSTED_EXTERNAL = "untrusted_external"


class ActionTier(StrEnum):
    """Risk tier for assistant actions."""

    READ = "read"
    WRITE_LOCAL = "write_local"
    EXTERNAL_SIDE_EFFECT = "external_side_effect"


class FirewallPolicyError(PermissionError):
    """Raised when the zero-trust action firewall blocks an unapproved action."""

    def __init__(
        self,
        message: str,
        *,
        action_tier: ActionTier,
        trust_level: TrustLevel,
        reason: str,
    ) -> None:
        super().__init__(message)
        self.action_tier = action_tier
        self.trust_level = trust_level
        self.reason = reason


_UNTRUSTED_SOURCES: frozenset[str] = frozenset(
    {
        "email",
        "email_diu",
        "email_personal",
        "gmail_diu",
        "gmail_personal",
        "chat_dm",
        "chat_group",
        "channel_post",
        "social_notif",
        "telegram",
        "whatsapp",
        "linkedin",
        "diu_notice",
        "job_board",
        "referral",
        "scraped",
        "scraped_job_description",
        "external",
    }
)

_TRUSTED_SOURCES: frozenset[str] = frozenset(
    {
        "trusted_user",
        "user",
        "local_user",
        "manual",
        "desktop_ui",
        "mcp_user",
    }
)


def classify_content_trust(
    source_type: str | None = None,
    platform: str | None = None,
) -> TrustLevel:
    """Classify provenance trust; external ingested items and scraped jobs default to untrusted."""
    candidates = [
        value.strip().lower()
        for value in (source_type, platform)
        if value is not None and value.strip()
    ]
    if not candidates:
        return TrustLevel.UNTRUSTED_EXTERNAL

    if any(candidate in _UNTRUSTED_SOURCES for candidate in candidates):
        return TrustLevel.UNTRUSTED_EXTERNAL

    if all(candidate in _TRUSTED_SOURCES for candidate in candidates):
        return TrustLevel.TRUSTED_USER

    return TrustLevel.UNTRUSTED_EXTERNAL


def enforce_action_policy(
    action_tier: ActionTier,
    trust_level: TrustLevel,
    has_explicit_approval: bool = False,
    reason: str = "",
) -> None:
    """Enforce zero-trust policy on external side effects sourced from untrusted content."""
    settings = get_settings()
    if not settings.FIREWALL_STRICT_MODE:
        return

    if (
        action_tier == ActionTier.EXTERNAL_SIDE_EFFECT
        and trust_level == TrustLevel.UNTRUSTED_EXTERNAL
        and not has_explicit_approval
    ):
        detail_reason = reason.strip() or "External side effect triggered from untrusted context."
        raise FirewallPolicyError(
            (
                "Zero-Trust Action Firewall blocked external side effect: "
                f"{detail_reason} Explicit user approval is required."
            ),
            action_tier=action_tier,
            trust_level=trust_level,
            reason=detail_reason,
        )
