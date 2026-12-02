import hmac
from typing import Annotated

from fastapi import Depends, Header, HTTPException, Request, status
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer

from backend.app.core.config import get_settings

_BEARER_SCHEME = HTTPBearer(auto_error=False)
_API_KEY_HEADER = APIKeyHeader(name="X-API-Key", auto_error=False)
_CONNECTOR_SECRET_HEADER = APIKeyHeader(name="X-Connector-Secret", auto_error=False)

_LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "::1"})
_PROXY_FORWARDING_HEADERS: tuple[str, ...] = (
    "x-forwarded-for",
    "forwarded",
    "x-real-ip",
)
_ALLOWED_LOCAL_ORIGINS: frozenset[str] = frozenset(
    {
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "http://localhost:3001",
        "http://127.0.0.1:3001",
        "http://localhost:8000",
        "http://127.0.0.1:8000",
    }
)


def _extract_candidate_token(
    bearer: HTTPAuthorizationCredentials | None,
    x_api_key: str | None,
) -> str | None:
    """Return the first non-empty bearer or X-API-Key credential."""
    if bearer is not None and bearer.credentials.strip():
        return bearer.credentials.strip()
    if x_api_key is not None and x_api_key.strip():
        return x_api_key.strip()
    return None


def _is_direct_loopback_request(request: Request) -> bool:
    """Return True only for direct loopback peers without proxy headers or foreign origins."""
    client_host = request.client.host if request.client is not None else None
    if client_host not in _LOOPBACK_HOSTS:
        return False

    if any(request.headers.get(header) for header in _PROXY_FORWARDING_HEADERS):
        return False

    origin = request.headers.get("origin")
    if origin is not None and origin.strip() and origin.strip() not in _ALLOWED_LOCAL_ORIGINS:
        return False

    return True


def require_owner_auth(
    request: Request,
    bearer: Annotated[HTTPAuthorizationCredentials | None, Depends(_BEARER_SCHEME)] = None,
    x_api_key: Annotated[str | None, Depends(_API_KEY_HEADER)] = None,
) -> str:
    """Authenticate owner requests via token, or allow direct unproxied loopback."""
    settings = get_settings()
    configured_token = (settings.OWNER_API_TOKEN or "").strip()
    candidate = _extract_candidate_token(bearer, x_api_key)

    if configured_token:
        if not candidate or not hmac.compare_digest(candidate, configured_token):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or missing owner authentication credentials.",
                headers={"WWW-Authenticate": "Bearer"},
            )
        return "owner:token"

    if settings.AUTH_ALLOW_LOOPBACK_BYPASS and _is_direct_loopback_request(request):
        return "owner:loopback"

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=(
            "Owner authentication required. Configure OWNER_API_TOKEN and supply a "
            "Bearer or X-API-Key token."
        ),
        headers={"WWW-Authenticate": "Bearer"},
    )


def require_connector_or_owner_auth(
    bearer: Annotated[HTTPAuthorizationCredentials | None, Depends(_BEARER_SCHEME)] = None,
    x_api_key: Annotated[str | None, Depends(_API_KEY_HEADER)] = None,
    x_connector_secret: Annotated[str | None, Depends(_CONNECTOR_SECRET_HEADER)] = None,
) -> str:
    """Fail-closed auth for connector ingestion endpoints (never bypasses on loopback)."""
    settings = get_settings()
    owner_token = (settings.OWNER_API_TOKEN or "").strip()
    connector_token = (settings.CONNECTOR_API_TOKEN or "").strip()

    if not owner_token and not connector_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=(
                "Connector authentication required. Configure CONNECTOR_API_TOKEN or "
                "OWNER_API_TOKEN."
            ),
            headers={"WWW-Authenticate": "Bearer"},
        )

    if connector_token:
        connector_candidate = (
            x_connector_secret.strip()
            if x_connector_secret and x_connector_secret.strip()
            else _extract_candidate_token(bearer, x_api_key)
        )
        if connector_candidate and hmac.compare_digest(connector_candidate, connector_token):
            return "connector:token"

    if owner_token:
        owner_candidate = _extract_candidate_token(bearer, x_api_key)
        if owner_candidate and hmac.compare_digest(owner_candidate, owner_token):
            return "owner:token"

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or missing connector/owner authentication credentials.",
        headers={"WWW-Authenticate": "Bearer"},
    )


def require_whatsapp_webhook_auth(
    x_webhook_secret: Annotated[str | None, Header(alias="X-Webhook-Secret")] = None,
) -> str:
    """Fail-closed authentication for the WhatsApp webhook bridge."""
    settings = get_settings()
    configured_secret = (settings.WHATSAPP_WEBHOOK_SECRET or "").strip()
    if not configured_secret:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="WHATSAPP_WEBHOOK_SECRET is not configured; webhook endpoint is disabled.",
        )

    provided = (x_webhook_secret or "").strip()
    if not provided or not hmac.compare_digest(provided, configured_secret):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing X-Webhook-Secret",
        )
    return "webhook:whatsapp"
