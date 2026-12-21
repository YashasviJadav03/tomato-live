from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field, SecretStr

from app.actors.models import ActorRole


class LoginRequest(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "examples": [{"email": "customer@example.com", "password": "<password>"}]
        },
    )

    email: EmailStr = Field(max_length=254)
    password: SecretStr = Field(min_length=1, max_length=256)


class ActorIdentity(BaseModel):
    id: UUID
    role: ActorRole


class ActorDetails(ActorIdentity):
    rider_capacity: int | None = None
    restaurant_name: str | None = None


class LoginResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int
    actor: ActorIdentity
