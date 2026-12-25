"""Authenticated, bounded Telegram webhook intake endpoint."""

import logging
import re

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import get_settings
from app.core.database import get_session_factory
from app.modules.messaging.inbound_repository import persist_inbound_update
from app.modules.messaging.telegram_webhook import (
    MAX_WEBHOOK_BODY_BYTES,
    WebhookConfigurationError,
    authenticate_webhook_secret,
    ensure_webhook_configuration,
    ingress_rate_limiter,
    normalize_telegram_update,
    parse_strict_json,
)

logger = logging.getLogger(__name__)
router = APIRouter()
_CONTENT_LENGTH = re.compile(r"[0-9]+\Z")


@router.post("/webhooks/telegram")
async def receive_telegram_update(request: Request) -> Response:
    """Authenticate, normalize, and durably deduplicate one Telegram update."""
    settings = get_settings()
    if not settings.telegram_webhook_enabled:
        return Response(status_code=404)
    try:
        ensure_webhook_configuration(settings)
    except WebhookConfigurationError:
        return JSONResponse({"detail": "Webhook unavailable."}, status_code=503)

    peer = request.client.host if request.client is not None else "unknown"
    rate_result = ingress_rate_limiter.allow(
        peer,
        limit=settings.telegram_webhook_rate_limit_requests,
        window_seconds=settings.telegram_webhook_rate_limit_window_seconds,
    )
    if not rate_result.allowed:
        return JSONResponse(
            {"detail": "Too many requests."},
            status_code=429,
            headers={"Retry-After": str(rate_result.retry_after_seconds)},
        )

    if not authenticate_webhook_secret(
        request.headers.getlist("X-Telegram-Bot-Api-Secret-Token"), settings
    ):
        return JSONResponse({"detail": "Unauthorized."}, status_code=401)

    content_lengths = request.headers.getlist("Content-Length")
    if len(content_lengths) > 1 or (
        content_lengths
        and (
            not _CONTENT_LENGTH.fullmatch(content_lengths[0])
            or int(content_lengths[0]) > MAX_WEBHOOK_BODY_BYTES
        )
    ):
        return JSONResponse({"detail": "Invalid request size."}, status_code=413)

    if (
        request.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
        != "application/json"
    ):
        return Response(status_code=200)

    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_WEBHOOK_BODY_BYTES:
            return JSONResponse({"detail": "Request too large."}, status_code=413)
        body.extend(chunk)

    parsed = parse_strict_json(bytes(body))
    if parsed is None:
        return Response(status_code=200)
    try:
        normalized = normalize_telegram_update(parsed, settings)
    except WebhookConfigurationError:
        return JSONResponse({"detail": "Webhook unavailable."}, status_code=503)
    if normalized is None:
        return Response(status_code=200)

    try:
        with get_session_factory(settings)() as session:
            result = persist_inbound_update(session, settings, normalized)
            if result.rate_limited:
                return JSONResponse(
                    {"detail": "Too many attempts."},
                    status_code=429,
                    headers={"Retry-After": str(result.retry_after_seconds)},
                )
            session.commit()
    except SQLAlchemyError as error:
        logger.warning("Telegram webhook receipt failed (%s).", type(error).__name__)
        return JSONResponse(
            {"detail": "Webhook receipt unavailable."},
            status_code=503,
            headers={"Retry-After": "3"},
        )
    except Exception as error:
        # Configuration and driver exception messages can contain sensitive values.
        logger.warning("Telegram webhook intake failed (%s).", type(error).__name__)
        return JSONResponse(
            {"detail": "Webhook receipt unavailable."},
            status_code=503,
            headers={"Retry-After": "3"},
        )
    return Response(status_code=200)
