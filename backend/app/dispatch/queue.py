from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import cast
from uuid import UUID, uuid4

from sqlalchemy import and_, case, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.orders.models import DispatchJob


@dataclass(frozen=True, slots=True)
class Claim:
    job_id: UUID
    order_id: UUID
    token: str
    recovered: bool


class LeaseLost(Exception):
    """The current claim may no longer change the job or its order."""


async def db_time(session: AsyncSession) -> datetime:
    return cast(datetime, (await session.execute(select(func.clock_timestamp()))).scalar_one())


async def claim_jobs(
    sessions: async_sessionmaker[AsyncSession],
    worker_id: str,
    limit: int,
    lease_seconds: float,
) -> list[Claim]:
    async with sessions.begin() as session:
        now = func.statement_timestamp()
        due = case(
            (DispatchJob.state == "PENDING", DispatchJob.run_after),
            else_=DispatchJob.lease_expires_at,
        )
        jobs = list(
            await session.scalars(
                select(DispatchJob)
                .where(
                    or_(
                        and_(DispatchJob.state == "PENDING", DispatchJob.run_after <= now),
                        and_(DispatchJob.state == "LEASED", DispatchJob.lease_expires_at <= now),
                    )
                )
                .order_by(due, DispatchJob.id)
                .limit(limit)
                .with_for_update(skip_locked=True)
            )
        )
        if not jobs:
            return []
        deadline = await db_time(session) + timedelta(seconds=lease_seconds)
        claims = []
        for job in jobs:
            token = f"{worker_id}:{uuid4().hex}"
            claims.append(Claim(job.id, job.order_id, token, job.state == "LEASED"))
            job.state = "LEASED"
            job.lease_owner = token
            job.lease_expires_at = deadline
            job.attempts += 1
        return claims


async def lock_job(session: AsyncSession, claim: Claim) -> DispatchJob:
    job = await session.scalar(
        select(DispatchJob).where(DispatchJob.id == claim.job_id).with_for_update()
    )
    if job is None or job.state != "LEASED" or job.lease_owner != claim.token:
        raise LeaseLost
    await check_lease(session, job)
    return job


async def check_lease(session: AsyncSession, job: DispatchJob) -> datetime:
    now = await db_time(session)
    if job.lease_expires_at is None or now >= job.lease_expires_at:
        raise LeaseLost
    return now


async def finish_claim(
    session: AsyncSession,
    claim: Claim,
    *,
    state: str = "PENDING",
    run_after: datetime | None = None,
    failure: str | None = None,
) -> None:
    # Flush the business changes before fencing the final write. A lost lease rolls them all back.
    await session.flush()
    changes = {
        "state": state,
        "lease_owner": None,
        "lease_expires_at": None,
        "last_failure_code": failure,
    }
    result = await session.scalar(
        update(DispatchJob)
        .where(
            DispatchJob.id == claim.job_id,
            DispatchJob.state == "LEASED",
            DispatchJob.lease_owner == claim.token,
            DispatchJob.lease_expires_at > func.clock_timestamp(),
        )
        .values(**changes, run_after=DispatchJob.run_after if run_after is None else run_after)
        .returning(DispatchJob.id)
        .execution_options(synchronize_session=False)
    )
    if result is None:
        raise LeaseLost


async def lock_order_job(session: AsyncSession, order_id: UUID) -> DispatchJob:
    return (
        await session.scalars(
            select(DispatchJob).where(DispatchJob.order_id == order_id).with_for_update()
        )
    ).one()


def complete_accepted_job(job: DispatchJob) -> None:
    """Complete an assigned order's job while holding its order and job locks."""
    job.state = "DONE"
    job.lease_owner = job.lease_expires_at = None
    job.last_failure_code = None


def requeue_revoked_offer(job: DispatchJob, now: datetime) -> None:
    """Invalidate any outstanding claim and put an unassigned order back on the queue."""
    job.state = "PENDING"
    job.run_after = now
    job.lease_owner = job.lease_expires_at = None
    job.last_failure_code = None
