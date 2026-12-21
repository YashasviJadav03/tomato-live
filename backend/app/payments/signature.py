import hmac
import re

from app.core.errors import PublicError

_SIGNATURE = re.compile(r"t=([0-9]{1,12}),\s*v1=([a-fA-F0-9]{64})", flags=re.ASCII)


def verify_signature(header: str, body: bytes, secret: bytes, *, now: int, tolerance: int) -> None:
    match = _SIGNATURE.fullmatch(header)
    if match is None:
        raise PublicError(401, "INVALID_PAYMENT_SIGNATURE", "Invalid payment signature")
    timestamp, signed_digest = match.groups()
    if abs(now - int(timestamp)) > tolerance:
        raise PublicError(401, "INVALID_PAYMENT_SIGNATURE", "Invalid payment signature")
    expected = hmac.digest(secret, timestamp.encode("ascii") + b"." + body, "sha256")
    if not hmac.compare_digest(expected, bytes.fromhex(signed_digest)):
        raise PublicError(401, "INVALID_PAYMENT_SIGNATURE", "Invalid payment signature")
