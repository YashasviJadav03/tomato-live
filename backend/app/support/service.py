import logging
import re
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.actors.models import Actor
from app.core.errors import PublicError
from app.core.logging import log_event
from app.orders.models import Order
from app.orders.policy import OrderStatus
from app.support.provider import PROVIDER_FAILURES, Intent, Provider
from app.support.schemas import Answer, Ask, Reason
from app.support.tools import ToolContext

REFERENCE = re.compile(
    r"(?<![0-9a-fA-F])[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}(?![0-9a-fA-F])"
)
DELAY_CUES = re.compile(r"\b(?:late|delay(?:ed|s)?|why|taking so long)\b", re.IGNORECASE)
ETA_CUES = re.compile(r"\b(?:eta|when|how long|arriv\w*)\b", re.IGNORECASE)


async def resolve(session: AsyncSession, actor: Actor, body: Ask) -> UUID | None:
    if body.order_id:
        return body.order_id
    references = {UUID(match) for match in REFERENCE.findall(body.question)}
    if len(references) == 1:
        return next(iter(references))
    if references:
        return None
    candidates = (
        await session.scalars(
            select(Order.id)
            .where(
                Order.customer_id == actor.id,
                Order.status.not_in((OrderStatus.DELIVERED, OrderStatus.CANCELLED)),
            )
            .limit(2)
        )
    ).all()
    return candidates[0] if len(candidates) == 1 else None


def intent_cues(question: str) -> list[Intent]:
    cues: list[Intent] = []
    if DELAY_CUES.search(question):
        cues.append("delay")
    if ETA_CUES.search(question):
        cues.append("eta")
    return cues or ["status"]


EXPLANATIONS = {
    Reason.PAYMENT_PENDING: "Payment is pending.",
    Reason.AWAITING_RESTAURANT_ACCEPTANCE: "Payment succeeded; awaiting restaurant acceptance.",
    Reason.RESTAURANT_PREPARATION: "The restaurant accepted the order and it is being prepared.",
    Reason.DISPATCH_SEARCH: "The order is ready and dispatch has not assigned a rider.",
    Reason.OFFER_TIMEOUT: "Dispatch has recorded at least one expired rider offer.",
    Reason.HIGH_DEMAND: "Measured nearby waiting orders exceed twice the available rider slots.",
    Reason.RIDER_OFFLINE: "The assigned rider has no fresh location update.",
    Reason.AWAITING_PICKUP: "A rider is assigned and pickup is pending.",
    Reason.IN_TRANSIT: "The order has been picked up and is in transit.",
    Reason.DELIVERED: "The order is delivered.",
    Reason.CANCELLED: "The order is cancelled.",
    Reason.UNKNOWN: "There is insufficient evidence to identify the operational cause.",
}


async def answer(
    question: str,
    context: ToolContext,
    provider: Provider | None = None,
    *,
    logger: logging.Logger | None = None,
) -> Answer:
    cues = intent_cues(question)
    intent = cues[0]
    mode = "deterministic_fallback"
    if provider is not None:
        try:
            intent = await provider.select("Support topics: " + ", ".join(cues), context)
            if context.used:
                mode = "llm_tools"
        except PROVIDER_FAILURES as exc:
            if logger is not None:
                log_event(
                    logger, logging.WARNING, "support_provider_fallback", failure=type(exc).__name__
                )
    # Required fields always come from the same authorized snapshot; no model text is used.
    for name in ("get_order_details", "get_delivery_eta", "get_delay_reason"):
        if name not in context.used:
            context.invoke(name)
    if intent == "delay" and "get_order_timeline" not in context.used:
        context.invoke("get_order_timeline")
    if intent in ("eta", "status") and "get_rider_location" not in context.used:
        context.invoke("get_rider_location")
    if logger is not None:
        log_event(
            logger, logging.INFO, "support_tools_used", mode=mode, tools=",".join(context.used)
        )
    delay = context.delay
    e = delay.evidence
    text = f"Order status: {e.status.value}. {EXPLANATIONS[delay.reason]}"
    if e.eta_quality == "complete":
        text += " Delivery is complete."
    elif e.eta_seconds is None:
        text += " A delivery ETA is currently unavailable."
    else:
        text += f" Estimated remaining time: {e.eta_seconds} seconds (not a guarantee)."
    if intent == "delay" and e.status not in (OrderStatus.DELIVERED, OrderStatus.CANCELLED):
        text += (
            " The internal dispatch waiting threshold has been reached."
            if delay.confirmed_delay
            else " A missed delivery deadline has not been established."
        )
    return Answer(
        answer=text,
        order_id=context.order_id,
        status=e.status,
        eta_seconds=e.eta_seconds,
        delay_reason=delay.reason,
        tools_used=context.used,
        grounded=True,
        response_mode=mode,
        delay=delay,
        order_version=context.order_version,
    )


def clarification() -> Answer:
    return Answer(
        answer="Please provide the order ID you want to ask about.",
        response_mode="clarification",
    )


def validate_question(body: Ask) -> None:
    if not body.question.strip():
        raise PublicError(422, "VALIDATION_ERROR", "Question must not be blank")
