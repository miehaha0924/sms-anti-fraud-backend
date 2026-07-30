"""Rules management: keyword rules, combo rules, blacklist."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import TokenData, get_current_user, require_admin
from app.database import get_session
from app.models import Blacklist, ComboRule, KeywordRule
from app.schemas.rule import (
    ComboRuleToggle,
    KeywordRuleCreate,
    KeywordRuleToggle,
    KeywordRuleUpdate,
)

router = APIRouter(prefix="/api/rules", tags=["rules"])


# ── keyword rules ──────────────────────────────────────────────────────────────

@router.get("")
async def list_rules(
    current_user: TokenData = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    """List all rules (keyword, combo, blacklist)."""
    keywords = (await session.scalars(select(KeywordRule))).all()
    combos = (await session.scalars(select(ComboRule))).all()
    blacklist = (await session.scalars(select(Blacklist))).all()
    return {
        "keywords": [
            {
                "id": row.id,
                "category": row.category,
                "keyword": row.keyword,
                "weight": row.weight,
                "is_regex": row.is_regex,
                "enabled": row.enabled,
            }
            for row in keywords
        ],
        "combos": [
            {
                "id": row.id,
                "category": row.category,
                "keywords": row.keywords,
                "bonus_weight": row.bonus_weight,
                "enabled": row.enabled,
            }
            for row in combos
        ],
        "blacklist": [
            {
                "id": row.id,
                "item_type": row.item_type,
                "item_value": row.item_value,
                "source": row.source,
            }
            for row in blacklist
        ],
    }


@router.post("/keyword", status_code=status.HTTP_201_CREATED)
async def create_keyword_rule(
    body: KeywordRuleCreate,
    current_user: TokenData = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
):
    """Create a new keyword rule (admin only)."""
    rule = KeywordRule(
        category=body.category,
        keyword=body.keyword,
        weight=body.weight,
        is_regex=body.is_regex,
        enabled=True,
    )
    session.add(rule)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="该分类和关键词组合已存在",
        )
    await session.refresh(rule)
    return {
        "id": rule.id,
        "category": rule.category,
        "keyword": rule.keyword,
        "weight": rule.weight,
        "is_regex": rule.is_regex,
        "enabled": rule.enabled,
    }


@router.put("/keyword/{rule_id}")
async def update_keyword_rule(
    rule_id: int,
    body: KeywordRuleUpdate,
    current_user: TokenData = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
):
    """Update a keyword rule (admin only)."""
    rule = await session.get(KeywordRule, rule_id)
    if not rule:
        raise HTTPException(status_code=404, detail="关键词规则不存在")
    if body.category is not None:
        rule.category = body.category
    if body.keyword is not None:
        rule.keyword = body.keyword
    if body.weight is not None:
        rule.weight = body.weight
    if body.is_regex is not None:
        rule.is_regex = body.is_regex
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="该分类和关键词组合已存在",
        )
    await session.refresh(rule)
    return {
        "id": rule.id,
        "category": rule.category,
        "keyword": rule.keyword,
        "weight": rule.weight,
        "is_regex": rule.is_regex,
        "enabled": rule.enabled,
    }


@router.delete("/keyword/{rule_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_keyword_rule(
    rule_id: int,
    current_user: TokenData = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
):
    """Delete a keyword rule (admin only)."""
    rule = await session.get(KeywordRule, rule_id)
    if not rule:
        raise HTTPException(status_code=404, detail="关键词规则不存在")
    await session.delete(rule)
    await session.commit()


@router.patch("/keyword/{rule_id}/toggle")
async def toggle_keyword_rule(
    rule_id: int,
    body: KeywordRuleToggle,
    current_user: TokenData = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
):
    """Toggle keyword rule enabled status (admin only)."""
    rule = await session.get(KeywordRule, rule_id)
    if not rule:
        raise HTTPException(status_code=404, detail="关键词规则不存在")
    rule.enabled = body.enabled
    await session.commit()
    await session.refresh(rule)
    return {
        "id": rule.id,
        "enabled": rule.enabled,
        "updated_at": rule.updated_at,
    }


# ── combo rules ───────────────────────────────────────────────────────────────

@router.patch("/combo/{rule_id}/toggle")
async def toggle_combo_rule(
    rule_id: int,
    body: ComboRuleToggle,
    current_user: TokenData = Depends(require_admin),
    session: AsyncSession = Depends(get_session),
):
    """Toggle combo rule enabled status (admin only)."""
    rule = await session.get(ComboRule, rule_id)
    if not rule:
        raise HTTPException(status_code=404, detail="Combo规则不存在")
    rule.enabled = body.enabled
    await session.commit()
    await session.refresh(rule)
    return {
        "id": rule.id,
        "enabled": rule.enabled,
        "updated_at": rule.updated_at,
    }
