"""Local operator reconciliation. No handler can be executed via this API."""
from typing import Literal

from fastapi import APIRouter, HTTPException, Path, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator

from app.errors import ToolIdempotencyError

router = APIRouter(prefix="/api/web/invocations", tags=["invocations"])


class Resolution(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    target_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    outcome: Literal["succeeded", "failed"]
    actor: str = Field(min_length=1, max_length=128)
    evidence: str = Field(min_length=1, max_length=500)
    execution_stopped: StrictBool

    @field_validator("execution_stopped")
    @classmethod
    def stopped(cls, value):
        if not value:
            raise ValueError("请先确认原执行已停止，并核对外部结果。")
        return value


@router.get("")
def reviews(request: Request, resolved: bool = False, limit: int = Query(50, ge=1, le=200),
            offset: int = Query(0, ge=0, le=2**31 - 1)):
    repo = request.app.state.runtime.tool_gateway.invocation_repo
    items = repo.list_reviews(resolved=resolved, limit=limit + 1, offset=offset)
    return {"items": items[:limit], "has_more": len(items) > limit}


@router.post("/{review_id}/resolve")
def record_resolution(request: Request, body: Resolution, review_id: str = Path(min_length=1, max_length=64)):
    repo = request.app.state.runtime.tool_gateway.invocation_repo
    try:
        return repo.resolve(review_id, **body.model_dump(exclude={"execution_stopped"}))
    except KeyError as exc:
        raise HTTPException(404, "记录不存在或执行已正常完成，请刷新列表。") from exc
    except ToolIdempotencyError as exc:
        raise HTTPException(409, str(exc)) from exc
