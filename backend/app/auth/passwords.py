from dataclasses import dataclass
from secrets import token_urlsafe

from anyio import CapacityLimiter, to_thread
from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError

_HASHER = PasswordHasher(time_cost=2, memory_cost=19 * 1024, parallelism=1, type=Type.ID)


async def hash_password(password: str) -> str:
    return await to_thread.run_sync(_HASHER.hash, password)


async def password_matches(
    encoded: str, password: str, *, limiter: CapacityLimiter | None = None
) -> bool:
    try:
        return await to_thread.run_sync(_HASHER.verify, encoded, password, limiter=limiter)
    except (VerificationError, InvalidHashError):
        return False


@dataclass(frozen=True)
class PasswordVerifier:
    fallback_hash: str
    limiter: CapacityLimiter

    @classmethod
    async def create(cls) -> "PasswordVerifier":
        return cls(await hash_password(token_urlsafe(32)), CapacityLimiter(4))

    async def verify(self, encoded: str | None, password: str) -> bool:
        # Unknown accounts take the same Argon2id path with a process-local dummy hash.
        matches = await password_matches(
            encoded or self.fallback_hash, password, limiter=self.limiter
        )
        return encoded is not None and matches
