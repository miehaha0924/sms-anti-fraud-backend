from __future__ import annotations

import asyncio

import yaml
from sqlalchemy import select

from app.database import SessionLocal
from app.models import Blacklist, ComboRule, KeywordRule
from app.services.factory import seed_specs


async def seed() -> None:
    keywords, combos = seed_specs()
    blacklist_path = __import__("pathlib").Path(__file__).parents[1] / "config" / "seed" / "blacklist_seed.yaml"
    blacklist = yaml.safe_load(blacklist_path.read_text(encoding="utf-8"))["items"]
    async with SessionLocal() as session:
        existing_keywords = {(row.category, row.keyword) for row in (await session.scalars(select(KeywordRule))).all()}
        existing_combos = {(row.category, tuple(row.keywords)) for row in (await session.scalars(select(ComboRule))).all()}
        existing_blacklist = {(row.item_type, row.item_value) for row in (await session.scalars(select(Blacklist))).all()}
        session.add_all(KeywordRule(category=item.category, keyword=item.keyword, weight=item.weight, is_regex=item.is_regex) for item in keywords if (item.category, item.keyword) not in existing_keywords)
        session.add_all(ComboRule(category=item.category, keywords=list(item.keywords), bonus_weight=item.bonus_weight) for item in combos if (item.category, item.keywords) not in existing_combos)
        session.add_all(Blacklist(**item) for item in blacklist if (item["item_type"], item["item_value"]) not in existing_blacklist)
        await session.commit()
        print(f"规则种子完成：关键词 {len(keywords)}，组合 {len(combos)}，黑名单 {len(blacklist)}")


if __name__ == "__main__":
    asyncio.run(seed())

