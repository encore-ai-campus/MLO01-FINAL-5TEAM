import logging
from pathlib import Path
from secrets import compare_digest
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field


app = FastAPI(title="Internal recommendation API", openapi_url=None)
logger = logging.getLogger("uvicorn.error")
bearer = HTTPBearer(auto_error=False)
internal_token = Path("/run/secrets/recommendation_token").read_bytes().strip()
if not internal_token:
    raise RuntimeError("The recommendation service token is empty")


class RecommendationResponse(BaseModel):
    request_id: UUID
    status: Literal["stub"] = "stub"
    recommendations: list[str] = Field(default_factory=list)


@app.post("/internal/recommendations")
async def recommend(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    x_request_id: Annotated[UUID | None, Header()] = None,
) -> RecommendationResponse:
    request_id = x_request_id or uuid4()
    if credentials is None or not compare_digest(credentials.credentials.encode(), internal_token):
        logger.warning("recommendation request_id=%s decision=deny status=401", request_id)
        raise HTTPException(
            status_code=401,
            detail="Internal service authentication required",
            headers={"WWW-Authenticate": "Bearer", "X-Request-ID": str(request_id)},
        )

    logger.info("recommendation request_id=%s decision=allow status=200", request_id)
    return RecommendationResponse(request_id=request_id)
