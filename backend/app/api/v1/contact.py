"""Contact Us endpoint with validation, anti-spam protection, and real SMTP delivery."""
import ipaddress
import logging
from typing import List, Optional

from fastapi import APIRouter, Request, status

from app.core.config import settings
from app.core.errors import AppException
from app.core.rate_limit import SlidingWindowRateLimiter
from app.core.responses import success_response
from app.schemas.contact import ContactRequest
from app.services.email_service import EmailDeliveryError, EmailService

logger = logging.getLogger("reqlint.contact")
router = APIRouter(tags=["Contact"])

# Simple in-memory per-IP sliding window rate limiter (5 requests / 10 minutes)
_rate_limiter = SlidingWindowRateLimiter(
    window_seconds=600,
    max_requests=5,
    error_message="Terlalu banyak permintaan kontak. Silakan coba lagi beberapa menit lagi.",
)
_ip_hits = _rate_limiter.hits


def _parse_ip(raw: str) -> Optional[ipaddress._BaseAddress]:
    try:
        return ipaddress.ip_address(raw.strip())
    except ValueError:
        return None


def _trusted_networks() -> List[ipaddress._BaseNetwork]:
    nets: List[ipaddress._BaseNetwork] = []
    for entry in (settings.TRUSTED_PROXY_IPS or "").split(","):
        item = entry.strip()
        if not item:
            continue
        try:
            nets.append(ipaddress.ip_network(item, strict=False))
        except ValueError:
            logger.warning("Ignoring invalid TRUSTED_PROXY_IPS entry: %s", item)
    return nets


def _is_trusted_proxy(host: str, networks: List[ipaddress._BaseNetwork]) -> bool:
    addr = _parse_ip(host)
    if addr is None:
        return False
    return any(addr in net for net in networks)


def _extract_client_ip(request: Request) -> str:
    """Return client IP, trusting forwarded headers only when sent via a trusted proxy."""
    peer_host = request.client.host if request.client and request.client.host else "unknown"
    networks = _trusted_networks()
    if not _is_trusted_proxy(peer_host, networks):
        return peer_host

    xff = request.headers.get("x-forwarded-for", "")
    if xff:
        # Walk right-to-left so spoofed left-side entries cannot bypass rate limiting.
        candidates = [part.strip() for part in xff.split(",") if part.strip()]
        for raw_ip in reversed(candidates):
            parsed = _parse_ip(raw_ip)
            if parsed is None:
                continue
            if not any(parsed in net for net in networks):
                return str(parsed)
        for raw_ip in reversed(candidates):
            parsed = _parse_ip(raw_ip)
            if parsed is not None:
                return str(parsed)

    x_real_ip = request.headers.get("x-real-ip", "").strip()
    if x_real_ip:
        parsed = _parse_ip(x_real_ip)
        if parsed is not None:
            return str(parsed)

    return peer_host


def _check_rate_limit(client_ip: str) -> None:
    _rate_limiter.check(client_ip)


@router.post("/contact", status_code=status.HTTP_200_OK, summary="Send Contact Us message")
async def send_contact_message(payload: ContactRequest, request: Request):
    # Honeypot check against automated bots
    if payload.website and payload.website.strip():
        raise AppException(
            message="Permintaan ditolak oleh filter anti-spam.",
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            error_code="SPAM_DETECTED",
        )

    client_ip = _extract_client_ip(request)
    _check_rate_limit(client_ip)

    recipient = (settings.CONTACT_RECIPIENT_EMAIL or "").strip()
    if not recipient or not EmailService.is_configured():
        logger.error("Contact Us email not configured (SMTP_HOST or CONTACT_RECIPIENT_EMAIL missing)")
        raise AppException(
            message="Layanan pengiriman email kontak belum dikonfigurasi pada server.",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            error_code="EMAIL_NOT_CONFIGURED",
        )

    email_body = (
        f"Pesan baru dari formulir Contact Us ReqLint:\n\n"
        f"Nama   : {payload.name}\n"
        f"Email  : {payload.email}\n"
        f"Subjek : {payload.subject}\n\n"
        f"Pesan:\n{payload.message}\n"
    )

    try:
        await EmailService.send_email(
            to_email=recipient,
            subject=f"[ReqLint Contact] {payload.subject}",
            body=email_body,
            reply_to=str(payload.email),
        )
    except EmailDeliveryError as exc:
        raise AppException(
            message="Gagal mengirim pesan melalui penyedia email. Silakan coba lagi nanti.",
            status_code=status.HTTP_502_BAD_GATEWAY,
            error_code=exc.code,
        ) from exc

    logger.info("Contact Us email delivered to configured recipient")
    return success_response(
        message="Pesan Anda telah berhasil dikirim.",
        data={"delivered": True},
        status_code=status.HTTP_200_OK,
    )
