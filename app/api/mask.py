"""Phone mask rule CRUD endpoints."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import TokenData, get_current_user, require_admin
from app.core.masker import DataMasker
from app.database import get_session
from app.models import PhoneMaskRule
from app.schemas.mask import (
    MaskPreviewResponse,
    PhoneMaskRuleCreate,
    PhoneMaskRuleResponse,
    PhoneMaskRuleUpdate,
)

router = APIRouter(prefix="/api/mask-rules", tags=["mask-rules"])


def _rule_to_response(rule: PhoneMaskRule) -> PhoneMaskRuleResponse:
    return PhoneMaskRuleResponse(
        id=rule.id,
        name=rule.name,
        mask_type=rule.mask_type,
        reveal_prefix=rule.reveal_prefix,
        mask_length=rule.mask_length,
        reveal_suffix=rule.reveal_suffix,
        enabled=rule.enabled,
    )


@router.get("", response_model=list[PhoneMaskRuleResponse])
async def list_mask_rules(
    current_user: TokenData = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    """List all phone mask rules."""
    rules = (await session.scalars(select(PhoneMaskRule).order_by(PhoneMaskRule.id))).all()
    return [_rule_to_response(r) for r in rules]


@router.post("", response_model=PhoneMaskRuleResponse, status_code=status.HTTP_201_CREATED)
async def create_mask_rule(
    body: PhoneMaskRuleCreate,
    current_user: TokenData = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
):
    """Create a new phone mask rule (admin only)."""
    rule = PhoneMaskRule(
        name=body.name,
        mask_type=body.mask_type,
        reveal_prefix=body.reveal_prefix,
        mask_length=body.mask_length,
        reveal_suffix=body.reveal_suffix,
        enabled=True,
    )
    session.add(rule)
    await session.commit()
    await session.refresh(rule)
    return _rule_to_response(rule)


@router.put("/{rule_id}", response_model=PhoneMaskRuleResponse)
async def update_mask_rule(
    rule_id: int,
    body: PhoneMaskRuleUpdate,
    current_user: TokenData = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
):
    """Update a phone mask rule (admin only)."""
    rule = await session.get(PhoneMaskRule, rule_id)
    if not rule:
        raise HTTPException(status_code=404, detail="屏蔽规则不存在")
    if body.name is not None:
        rule.name = body.name
    if body.mask_type is not None:
        rule.mask_type = body.mask_type
    if body.reveal_prefix is not None:
        rule.reveal_prefix = body.reveal_prefix
    if body.mask_length is not None:
        rule.mask_length = body.mask_length
    if body.reveal_suffix is not None:
        rule.reveal_suffix = body.reveal_suffix
    if body.enabled is not None:
        rule.enabled = body.enabled
    await session.commit()
    await session.refresh(rule)
    return _rule_to_response(rule)


@router.delete("/{rule_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_mask_rule(
    rule_id: int,
    current_user: TokenData = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
):
    """Delete a phone mask rule (admin only)."""
    rule = await session.get(PhoneMaskRule, rule_id)
    if not rule:
        raise HTTPException(status_code=404, detail="屏蔽规则不存在")
    await session.delete(rule)
    await session.commit()


@router.patch("/{rule_id}/toggle", response_model=PhoneMaskRuleResponse)
async def toggle_mask_rule(
    rule_id: int,
    current_user: TokenData = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
):
    """Toggle phone mask rule enabled status (admin only)."""
    rule = await session.get(PhoneMaskRule, rule_id)
    if not rule:
        raise HTTPException(status_code=404, detail="屏蔽规则不存在")
    rule.enabled = not rule.enabled
    await session.commit()
    await session.refresh(rule)
    return _rule_to_response(rule)


@router.get("/preview", response_model=MaskPreviewResponse)
async def preview_mask(
    phone: str = Query(..., description="手机号"),
    current_user: TokenData = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    """Preview masked phone number."""
    rule = await session.scalar(
        select(PhoneMaskRule).where(PhoneMaskRule.enabled == True).limit(1)
    )
    masker = DataMasker(current_user.role)
    if current_user.role == "admin":
        masked = phone
        rule_id = None
        rule_name = None
    else:
        masked = masker.mask_phone(phone, rule)
        rule_id = rule.id if rule else None
        rule_name = rule.name if rule else None
    return MaskPreviewResponse(
        original=phone,
        masked=masked,
        rule_id=rule_id,
        rule_name=rule_name,
    )
