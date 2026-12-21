import hmac
from secrets import token_bytes

import pytest

from app.core.errors import PublicError
from app.payments.signature import verify_signature


@pytest.mark.parametrize("delta", [-301, -300, 0, 300, 301])
def test_signed_timestamp_boundaries(delta: int) -> None:
    now = 1_800_000_000
    timestamp = str(now + delta)
    secret = token_bytes(32)
    body = b'{ "type": "payment.succeeded" }'
    digest = hmac.digest(secret, timestamp.encode() + b"." + body, "sha256").hex()
    header = f"t={timestamp}, v1={digest}"
    if abs(delta) <= 300:
        verify_signature(header, body, secret, now=now, tolerance=300)
    else:
        with pytest.raises(PublicError, match="INVALID_PAYMENT_SIGNATURE"):
            verify_signature(header, body, secret, now=now, tolerance=300)


def test_exact_timestamp_and_bytes_are_signed() -> None:
    secret = token_bytes(32)
    timestamp = "01800000000"
    body = b'{ "key": "value" }\n'
    digest = hmac.digest(secret, timestamp.encode() + b"." + body, "sha256").hex()
    verify_signature(
        f"t={timestamp},v1={digest.upper()}", body, secret, now=int(timestamp), tolerance=300
    )
    for header, received_body in [
        (f"t={int(timestamp)},v1={digest}", body),
        (f"t={timestamp},v1={digest}", b'{"key":"value"}'),
        (f"t={timestamp},v1={digest},v1={digest}", body),
        (f"t={timestamp},t={timestamp},v1={digest}", body),
        (f"t={timestamp},v1=short", body),
        (f"t=nope,v1={digest}", body),
        ("", body),
    ]:
        with pytest.raises(PublicError, match="INVALID_PAYMENT_SIGNATURE"):
            verify_signature(header, received_body, secret, now=int(timestamp), tolerance=300)
