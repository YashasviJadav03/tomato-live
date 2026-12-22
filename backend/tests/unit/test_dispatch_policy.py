from datetime import UTC, datetime, timedelta

from app.core.config import Settings
from app.dispatch.eligibility import OFFER_LIFETIME, offer_is_live
from app.dispatch.models import OfferStatus, RiderOffer
from app.dispatch.service import retry_at


def test_offer_validity_is_strict_at_expiry() -> None:
    expires = datetime(2026, 12, 22, tzinfo=UTC)
    offer = RiderOffer(
        status=OfferStatus.PENDING, created_at=expires - OFFER_LIFETIME, expires_at=expires
    )
    assert OFFER_LIFETIME == timedelta(seconds=30)
    assert offer_is_live(offer, expires - timedelta(microseconds=1))
    assert not offer_is_live(offer, expires)
    offer.status = OfferStatus.REVOKED
    assert not offer_is_live(offer, expires - timedelta(seconds=1))


def test_retry_stays_within_configured_jitter_window() -> None:
    now = datetime(2026, 12, 22, tzinfo=UTC)
    settings = Settings.model_construct(dispatch_retry_seconds=2)
    assert now + timedelta(seconds=2) <= retry_at(now, settings) <= now + timedelta(seconds=2.5)
