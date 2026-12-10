"""Standards-based VAPID Web Push adapter with restricted network destinations."""

import base64
import logging
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

import requests
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from py_vapid import Vapid
from pywebpush import WebPushException, webpush

from codex_buddy.domain.push import PushNotice, PushSubscription, decode_key
from codex_buddy.wire import encode


log = logging.getLogger(__name__)


class Delivery(StrEnum):
    """Provider response is not proof of display on the device."""

    ACCEPTED = "accepted"
    EXPIRED = "expired"
    FAILED = "failed"


class NoRedirectSession(requests.Session):
    """Prevent a browser-supplied endpoint from redirecting server egress."""

    def request(self, method: str, url: str, **kwargs: object) -> requests.Response:
        """Preserve TLS verification and never follow redirects."""
        kwargs["allow_redirects"] = False
        return super().request(method, url, **kwargs)


@dataclass(frozen=True, slots=True, kw_only=True)
class WebPush:
    """Own a deployment-selected VAPID private key."""

    private_key: Vapid
    public_key: str
    subject: str

    @classmethod
    def load(cls, key_file: str, subject: str) -> "WebPush":
        """Load a persistent private key and derive the matching public key."""
        path = Path(key_file)
        key = serialization.load_pem_private_key(path.read_bytes(), password=None)
        if not isinstance(key, ec.EllipticCurvePrivateKey) or not isinstance(
            key.curve, ec.SECP256R1
        ):
            raise ValueError("Web Push requires a P-256 private key")
        point = key.public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
        )
        return cls(
            private_key=Vapid.from_file(private_key_file=str(path)),
            public_key=base64.urlsafe_b64encode(point).rstrip(b"=").decode("ascii"),
            subject=subject,
        )

    def send(self, subscription: PushSubscription, notice: PushNotice) -> Delivery:
        """Send one metadata-only notification with a bounded transport timeout."""
        try:
            ec.EllipticCurvePublicKey.from_encoded_point(
                ec.SECP256R1(), decode_key(subscription.p256dh, 65)
            )
        except ValueError:
            return Delivery.EXPIRED
        try:
            with NoRedirectSession() as session:
                session.trust_env = False
                response = webpush(
                    subscription_info={
                        "endpoint": subscription.endpoint,
                        "keys": {"p256dh": subscription.p256dh, "auth": subscription.auth},
                    },
                    data=encode(notice),
                    vapid_private_key=self.private_key,
                    vapid_claims={"sub": self.subject},
                    timeout=5,
                    ttl=notice.ttl,
                    requests_session=session,
                )
            if 200 <= response.status_code < 300:
                return Delivery.ACCEPTED
            return Delivery.FAILED
        except WebPushException as exc:
            status = exc.response.status_code if exc.response is not None else None
            if status in (404, 410):
                return Delivery.EXPIRED
            log.warning("Web Push rejected, status=%s", status)
            return Delivery.FAILED
        except requests.RequestException:
            log.warning("Web Push transport unavailable")
            return Delivery.FAILED
