from app.orders.policy import OrderStatus, PaymentStatus
from app.support.schemas import Delay, Evidence, Reason


def classify(e: Evidence, threshold: int) -> Delay:
    stage = Reason.UNKNOWN
    reason = Reason.UNKNOWN
    confirmed = False
    if e.status is OrderStatus.DELIVERED:
        stage = reason = Reason.DELIVERED
    elif e.status is OrderStatus.CANCELLED:
        stage = reason = Reason.CANCELLED
    elif e.status is OrderStatus.PLACED:
        stage = reason = (
            Reason.PAYMENT_PENDING
            if e.payment_status is PaymentStatus.PENDING
            else Reason.AWAITING_RESTAURANT_ACCEPTANCE
        )
    elif e.status is OrderStatus.ACCEPTED:
        stage = reason = Reason.RESTAURANT_PREPARATION
    elif e.status is OrderStatus.READY and not e.assigned:
        stage = reason = Reason.DISPATCH_SEARCH
        if not e.pending_offer and e.expired_offers:
            reason = Reason.OFFER_TIMEOUT
        elif not e.pending_offer and e.high_pressure:
            reason = Reason.HIGH_DEMAND
        confirmed = e.stage_seconds >= threshold
    elif e.assigned and e.status in (OrderStatus.READY, OrderStatus.PICKED_UP):
        stage = Reason.AWAITING_PICKUP if e.status is OrderStatus.READY else Reason.IN_TRANSIT
        reason = stage
        if e.rider_online is False:
            reason = Reason.RIDER_OFFLINE
            # Missing/stale telemetry is a problem, not proof of a late delivery.
    return Delay(reason=reason, operational_stage=stage, confirmed_delay=confirmed, evidence=e)
