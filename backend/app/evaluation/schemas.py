from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class Coordinates(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lat: Annotated[float, Field(ge=-90, le=90, allow_inf_nan=False, strict=True)]
    lng: Annotated[float, Field(ge=-180, le=180, allow_inf_nan=False, strict=True)]


class EvaluationRequest(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "examples": [
                {
                    "riders": 100,
                    "restaurants": 10,
                    "customers": 300,
                    "near": {"lat": 23.0225, "lng": 72.5714},
                    "rider_capacity": 2,
                }
            ]
        },
    )

    riders: Annotated[int, Field(ge=0, strict=True, description="Subject to EVAL_MAX_RIDERS")]
    restaurants: Annotated[
        int, Field(ge=0, strict=True, description="Subject to EVAL_MAX_RESTAURANTS")
    ]
    customers: Annotated[int, Field(ge=0, strict=True, description="Subject to EVAL_MAX_CUSTOMERS")]
    near: Coordinates
    rider_capacity: Annotated[
        int, Field(gt=0, strict=True, description="Subject to EVAL_MAX_CAPACITY")
    ]


class IssuedActor(BaseModel):
    id: UUID
    token: str


class IssuedRider(IssuedActor):
    capacity: int


class EvaluationResponse(BaseModel):
    riders: list[IssuedRider]
    restaurants: list[IssuedActor]
    customers: list[IssuedActor]
