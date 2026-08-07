"""Worker mode configuration endpoints."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import TokenData, require_admin
from app.database import get_session
from app.models import WorkerModeConfig

router = APIRouter(prefix="/api/worker-mode", tags=["worker-mode"])

VALID_MODES = ["rule_only", "caller_llm", "full_llm"]

MODE_DESCRIPTIONS = {
    "rule_only": "纯规则判定：SMS和Caller均使用规则引擎，无LLM调用，速度快成本低，适用于快速测试",
    "caller_llm": "LLM号码研判：SMS使用规则引擎，Caller使用LLM二次深度研判，推荐生产环境使用",
    "full_llm": "全流程LLM：SMS和Caller均使用LLM研判，成本最高，适用于实验性场景",
}


class WorkerModeResponse(BaseModel):
    mode: str
    auto_run: bool
    description: str
    valid_modes: list[str]


class WorkerModeUpdate(BaseModel):
    mode: str
    auto_run: bool | None = None


@router.get("/current", response_model=WorkerModeResponse)
async def get_current_mode(session: AsyncSession = Depends(get_session)):
    """Get current worker mode configuration."""
    config = await session.scalar(select(WorkerModeConfig).limit(1))
    mode = config.mode if config else "caller_llm"
    auto_run = config.auto_run if config else True
    return WorkerModeResponse(
        mode=mode,
        auto_run=auto_run,
        description=MODE_DESCRIPTIONS.get(mode, ""),
        valid_modes=VALID_MODES,
    )


@router.put("", response_model=WorkerModeResponse)
async def update_mode(
    body: WorkerModeUpdate,
    current_user: TokenData = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
):
    """Update worker mode (admin only)."""
    if body.mode not in VALID_MODES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"无效模式，可选值: {VALID_MODES}",
        )
    config = await session.scalar(select(WorkerModeConfig).limit(1))
    if config:
        config.mode = body.mode
        if body.auto_run is not None:
            config.auto_run = body.auto_run
    else:
        config = WorkerModeConfig(mode=body.mode, auto_run=body.auto_run if body.auto_run is not None else True)
        session.add(config)
    await session.commit()

    # 触发 worker 重新加载配置
    from app.main import reload_workers_if_needed

    await reload_workers_if_needed()

    return WorkerModeResponse(
        mode=body.mode,
        auto_run=config.auto_run,
        description=MODE_DESCRIPTIONS.get(body.mode, ""),
        valid_modes=VALID_MODES,
    )
