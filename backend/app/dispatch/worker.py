import asyncio
import logging
import signal
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.logging import application_logger, log_event
from app.db.engine import make_engine
from app.dispatch.queue import Claim, claim_jobs
from app.dispatch.service import process_claim, retry_failure


async def run_claim(
    sessions: async_sessionmaker[AsyncSession],
    claim: Claim,
    settings: Settings,
    logger: logging.Logger,
    worker_id: str,
) -> None:
    try:
        result = await process_claim(sessions, claim, settings)
        fields: dict[str, str | int | float] = {
            "worker": worker_id,
            "search_ms": round(result.search_ms, 2),
            "contentions": result.contentions,
        }
        if result.first_offer_ms is not None:
            fields["ready_to_offer_ms"] = round(result.first_offer_ms, 2)
        log_event(logger, logging.INFO, result.outcome, **fields)
    except Exception as exc:
        failure = type(exc).__name__[:64]
        log_event(logger, logging.ERROR, "dispatch_failure", worker=worker_id, failure=failure)
        try:
            await retry_failure(sessions, claim, failure)
        except Exception as recovery:
            log_event(
                logger,
                logging.ERROR,
                "dispatch_retry_failed",
                worker=worker_id,
                failure=type(recovery).__name__,
            )


async def worker_loop(
    sessions: async_sessionmaker[AsyncSession],
    settings: Settings,
    stop: asyncio.Event,
    logger: logging.Logger,
    worker_id: str,
) -> None:
    while not stop.is_set():
        try:
            claims = await claim_jobs(
                sessions,
                worker_id,
                min(settings.dispatch_claim_batch_size, settings.dispatch_worker_concurrency),
                settings.dispatch_lease_seconds,
            )
        except Exception as exc:
            log_event(
                logger,
                logging.ERROR,
                "dispatch_claim_failed",
                worker=worker_id,
                failure=type(exc).__name__,
            )
            claims = []
        if claims:
            log_event(
                logger,
                logging.INFO,
                "dispatch_claimed",
                worker=worker_id,
                count=len(claims),
                recovered=sum(claim.recovered for claim in claims),
            )
            # Every claim starts immediately on a bounded worker slot.
            await asyncio.gather(
                *(run_claim(sessions, claim, settings, logger, worker_id) for claim in claims)
            )
        else:
            try:
                await asyncio.wait_for(stop.wait(), settings.dispatch_idle_seconds)
            except TimeoutError:
                pass


async def main() -> None:
    settings = Settings.from_environment()
    logger = application_logger()
    engine = make_engine(settings, worker_connections=settings.dispatch_worker_concurrency)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()

    def shutdown(signum: int, frame: object) -> None:
        loop.call_soon_threadsafe(stop.set)

    previous = {sig: signal.signal(sig, shutdown) for sig in (signal.SIGINT, signal.SIGTERM)}
    worker_id = uuid4().hex
    log_event(
        logger,
        logging.INFO,
        "dispatch_worker_started",
        worker=worker_id,
        concurrency=settings.dispatch_worker_concurrency,
    )
    try:
        await worker_loop(
            async_sessionmaker(engine, expire_on_commit=False), settings, stop, logger, worker_id
        )
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
        await engine.dispose()
        log_event(logger, logging.INFO, "dispatch_worker_stopped", worker=worker_id)


if __name__ == "__main__":
    asyncio.run(main())
