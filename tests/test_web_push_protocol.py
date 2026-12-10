"""Real VAPID signing and ECE encryption; intercept only the HTTP transport."""

import base64
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from cells import json


# Optional notifications extra: a [test]-only install must still collect.
http_ece = pytest.importorskip("http_ece")
requests = pytest.importorskip("requests")
pytest.importorskip("cryptography")
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

from codex_buddy.domain.events import Event, EventSource
from codex_buddy.domain.push import Delivery, PushSubscription, notice_for
from codex_buddy.runtime.web_push import WebPush


def b64(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode()


def unb64(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def point(key: ec.EllipticCurvePrivateKey) -> bytes:
    return key.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )


class PushTransport:
    def __init__(self, status: int) -> None:
        self.status = status
        self.requests: list[requests.PreparedRequest] = []

    def send(self, request: requests.PreparedRequest, **kwargs: object) -> requests.Response:
        self.requests.append(request)
        assert kwargs["verify"] is True
        assert kwargs["timeout"] == 5
        response = requests.Response()
        response.status_code = self.status
        response.request = request
        response.url = request.url
        response._content = b""
        response._content_consumed = True
        if self.status == 302:
            response.headers["Location"] = "https://untrusted.example/redirect"
        return response


def make_vapid(path: Path) -> tuple[WebPush, ec.EllipticCurvePrivateKey]:
    private = ec.generate_private_key(ec.SECP256R1())
    path.write_bytes(
        private.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
    )
    return WebPush.load(str(path), "mailto:operator@example.com"), private


@pytest.mark.parametrize(
    ("status", "delivery"),
    [(201, Delivery.ACCEPTED), (302, Delivery.FAILED), (410, Delivery.EXPIRED)],
)
def test_push_protocol_uses_real_crypto_and_never_redirects(
    tmp_path: Path,
    monkeypatch,
    status: int,
    delivery: Delivery,
) -> None:
    sender, vapid_private = make_vapid(tmp_path / "vapid.pem")
    browser_private = ec.generate_private_key(ec.SECP256R1())
    auth = b"0123456789abcdef"
    endpoint = "https://web.push.apple.com/fixture"
    subscription = PushSubscription(
        endpoint=endpoint, p256dh=b64(point(browser_private)), auth=b64(auth)
    )
    now = datetime.now(UTC)
    secret = str(uuid4())
    notice = notice_for(
        Event(
            id=uuid4(),
            source=EventSource.HOOK,
            kind="PermissionRequest",
            session_id=secret,
            at=now.isoformat(),
            prompt=secret,
        ),
        now,
    )
    assert notice is not None
    transport = PushTransport(status)
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", transport.send)
    assert sender.send(subscription, notice) is delivery
    (request,) = transport.requests
    assert request.url == endpoint
    assert request.headers["Content-Encoding"] == "aes128gcm"
    assert int(request.headers["TTL"]) == notice.ttl
    assert isinstance(request.body, bytes)
    plaintext = http_ece.decrypt(
        request.body, private_key=browser_private, auth_secret=auth, version="aes128gcm"
    )
    message = json.loads(plaintext)
    assert message["kind"] == notice.kind
    assert message["body"] == notice.body
    assert secret.encode() not in plaintext
    scheme, fields = request.headers["Authorization"].split(" ", 1)
    assert scheme.lower() == "vapid"
    params = dict(part.strip().split("=", 1) for part in fields.split(","))
    assert unb64(params["k"]) == point(vapid_private) == unb64(sender.public_key)
    head, claims, signature = params["t"].split(".")
    raw_signature = unb64(signature)
    der = encode_dss_signature(
        int.from_bytes(raw_signature[:32], "big"), int.from_bytes(raw_signature[32:], "big")
    )
    vapid_private.public_key().verify(
        der, (head + "." + claims).encode(), ec.ECDSA(hashes.SHA256())
    )
    payload = json.loads(unb64(claims))
    assert payload["aud"] == "https://web.push.apple.com"
    assert payload["sub"] == sender.subject
    assert int(now.timestamp()) < payload["exp"] <= int(now.timestamp()) + 86400
