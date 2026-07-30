from __future__ import annotations

from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Blacklist, BlacklistTraceback, CallerResult, DayEndDiff, SMSRecord
from app.core.entity_extractor import extract_entities
from app.core.url_analyzer import analyze_url_or_domain


class BlacklistTracebackService:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def _blacklist_item(self, item_type: str, item_value: str) -> Blacklist:
        existing = await self.session.scalar(
            select(Blacklist).where(Blacklist.item_type == item_type, Blacklist.item_value == item_value)
        )
        if existing is not None:
            return existing
        row = Blacklist(item_type=item_type, item_value=item_value, source="day_end_consensus")
        self.session.add(row)
        await self.session.flush()
        return row

    @staticmethod
    def _stable_entities(row: CallerResult) -> set[tuple[str, str]]:
        evidence = row.evidence or {}
        entity_summary = evidence.get("entity_summary") or {}
        entities = {("phone", row.caller)}
        for phone in entity_summary.get("phones_in_content") or []:
            entities.add(("phone", str(phone)))
        for url in entity_summary.get("urls") or []:
            analyzed = analyze_url_or_domain(str(url))
            if analyzed.host:
                entities.add(("domain", analyzed.host))
            entities.add(("url", analyzed.normalized))
        return entities

    async def _matched_sms(self, task_date: date, item_type: str, item_value: str) -> list[SMSRecord]:
        statement = select(SMSRecord).where(SMSRecord.task_date == task_date)
        if item_type == "phone":
            statement = statement.where((SMSRecord.caller == item_value) | SMSRecord.content.contains(item_value))
            return (await self.session.scalars(statement.order_by(SMSRecord.id))).all()

        records = (await self.session.scalars(statement.order_by(SMSRecord.id))).all()
        matched = []
        for record in records:
            entities = extract_entities(record.content)
            if item_type == "domain" and item_value in entities.domains:
                matched.append(record)
            elif item_type == "url" and item_value in entities.url_or_domain_variants:
                matched.append(record)
        return matched

    async def traceback(self, task_date: date) -> list[BlacklistTraceback]:
        consistent_callers = {
            row.caller
            for row in (
                await self.session.scalars(
                    select(DayEndDiff).where(
                        DayEndDiff.task_date == task_date,
                        DayEndDiff.diff_type.in_(["consistent", "category_diff"]),
                    )
                )
            ).all()
        }
        caller_rows = (
            await self.session.scalars(
                select(CallerResult).where(
                    CallerResult.task_date == task_date,
                    CallerResult.is_intermediate.is_(False),
                    CallerResult.label == "spam_sender",
                    CallerResult.confidence >= 0.9,
                )
            )
        ).all()

        tracebacks = []
        seen: set[tuple[str, str]] = set()
        for row in caller_rows:
            if row.caller not in consistent_callers:
                continue
            for item_type, item_value in self._stable_entities(row):
                key = (item_type, item_value)
                if key in seen:
                    continue
                seen.add(key)
                blacklist = await self._blacklist_item(item_type, item_value)
                matched = await self._matched_sms(task_date, item_type, item_value)
                if not matched:
                    continue
                tracebacks.append(
                    BlacklistTraceback(
                        blacklist_id=blacklist.id,
                        task_date=task_date,
                        hit_type=item_type,
                        hit_value=item_value,
                        matched_sms_count=len(matched),
                        matched_caller_count=len({item.caller for item in matched}),
                        sample_sms_ids=[item.id for item in matched[:20]],
                        action="trace_only",
                    )
                )
        self.session.add_all(tracebacks)
        return tracebacks
