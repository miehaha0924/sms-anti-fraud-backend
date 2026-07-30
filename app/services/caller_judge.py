from __future__ import annotations

import re

from app.core.llm_client import LLMClient
from app.schemas import CallerJudgment
from app.services.judging import CallerRuleEvaluator
from config.settings import (
    Settings,
    caller_label_from_risk,
    caller_risk_from_label,
    sanitize_caller_label,
    sanitize_caller_risk_level,
    sanitize_category,
)

_NUMBER_TYPE_LABELS = {
    "mobile": "普通手机号",
    "sms_port": "106 短信端口",
    "service": "服务号(95/400 类)",
    "landline": "固定电话",
    "intl": "境外号码",
    "unknown": "未知",
}

GEO_GUIDANCE = """
被叫归属地分布只是辅助证据，必须与短信内容语义联合判断，不能单独定性：
- 被叫高度集中在单一地市（尤其与主叫同城），且内容是该地可当面核实、有真实履约动作的业务（配送取件、到店核销、缴费提醒、校园/社区/物业通知、政务办理等），说明发送对象是真实的本地客户群，倾向于真实业务，可下调风险；
- 被叫覆盖大量省份且分布均匀，而内容却宣称本地化、定向化或熟人关系，这种地理形态与内容宣称的矛盾是群发撒网的重要信号，可上调风险；
- 被叫集中在极少数号段，说明按号段顺序扫号而非按真实客户名单发送，属于机器群发特征；
- 主叫为 106 短信端口或 95/400 类服务号时，全国分散是正常形态，不得据此上调风险；主叫为普通手机号或虚拟运营商号段却呈全国分散，才是异常；
- 同城集中不等于安全：本地化经营的赌博、放贷、招嫖、非法服务同样呈现同城集中，此时应以内容语义为准；
- 覆盖率偏低时该分布只是抽样估计，需相应降低权重。"""


def _format_ratio(value) -> str:
    return "未知" if value is None else str(value)


def _format_caller_belonging(profile: dict) -> str:
    province = profile.get("caller_province")
    city = profile.get("caller_city")
    if not province or not city:
        return "未知"
    carrier = profile.get("caller_carrier")
    suffix = f"（{carrier}{'，虚拟运营商' if profile.get('caller_is_mvno') else ''}）" if carrier else ""
    return f"{province} {city}{suffix}"


def _format_dist(dist: dict | None, limit: int = 8) -> str:
    if not dist:
        return "无"
    return "、".join(f"{name} {count}" for name, count in list(dist.items())[:limit])


def build_geo_section(profile: dict, *, min_coverage: float, min_sample: int) -> tuple[str, str]:
    """返回 (号码画像补充段, 判读指引)。归属地不可用时返回两个空串。

    两个占位符都挂在模板行尾，空串时渲染结果与未接入归属地的 prompt 逐字节一致。
    """
    coverage = profile.get("callee_geo_coverage")
    sample = profile.get("callee_geo_sample")
    if coverage is None or sample is None or coverage < min_coverage or sample < min_sample:
        return "", ""

    dist = profile.get("callee_geo_dist") or {}
    lines = [
        f"- 被叫归属地覆盖率: {coverage}（可解析 {sample} 个去重被叫）",
        f"- 主叫归属地: {_format_caller_belonging(profile)}，"
        f"号码类型: {_NUMBER_TYPE_LABELS.get(profile.get('caller_number_type'), '未知')}",
        f"- 触达省份数: {_format_ratio(profile.get('callee_province_count'))}，"
        f"地市数: {_format_ratio(profile.get('callee_city_count'))}",
        f"- 最集中地市: {profile.get('top_callee_city') or '未知'}"
        f"（占比 {_format_ratio(profile.get('top_callee_city_ratio'))}），"
        f"最集中省份: {profile.get('top_callee_province') or '未知'}"
        f"（占比 {_format_ratio(profile.get('top_callee_province_ratio'))}）",
        f"- 城市分散度(0~1，越接近 1 说明被叫越分散在越多不同城市): "
        f"{_format_ratio(profile.get('callee_city_entropy_norm'))}",
        f"- 与主叫同城被叫占比: {_format_ratio(profile.get('same_city_ratio'))}，"
        f"同省: {_format_ratio(profile.get('same_province_ratio'))}",
        f"- 被叫号段数: {_format_ratio(profile.get('callee_prefix_count'))}，"
        f"最大单一号段占比: {_format_ratio(profile.get('top_callee_prefix_ratio'))}",
        f"- 被叫地市 Top 分布: {_format_dist(dist.get('city'))}",
    ]
    return "\n" + "\n".join(lines), GEO_GUIDANCE


class CallerRuleJudge:
    def __init__(self, rule_engine: CallerRuleEvaluator):
        self.rule_engine = rule_engine
        self.llm_client = None

    async def judge(
        self,
        caller: str,
        profile: dict,
        top_contents: list[dict],
        *,
        task_date=None,
        batch_id: int | None = None,
        scope: str = "caller_judge",
    ) -> CallerJudgment:
        rule = self.rule_engine.judge_caller(profile)
        return CallerJudgment(
            rule.label,
            rule.category,
            rule.confidence,
            rule.reason,
            "rule",
            caller_risk_from_label(rule.label),
        )


class CallerLLMJudge:
    def __init__(self, llm_client: LLMClient, config: Settings):
        self.rule_engine = None
        self.llm_client = llm_client
        self._prompt_tpl = config.prompts.caller_judge
        self._llm_cfg = config.llm

    # ── prompt 构建 ──────────────────────────────────

    def _build_prompt(self, caller: str, profile: dict, top_contents: list[dict]) -> str:
        top_n = self._llm_cfg.caller_top_n
        limit = self._llm_cfg.caller_content_limit
        lines = []
        for i, item in enumerate(top_contents[:top_n], 1):
            content = item.get("content") or ""
            masked = re.sub(r"https?://\S+", "[URL]", content, flags=re.IGNORECASE)[:limit]
            lines.append(f"  {i}. [出现{item['count']}次，MD5变体{item['variant_count']}种] {masked}")
        formatted = "\n".join(lines) or "  （无代表性短信）"

        geo_section, geo_guidance = build_geo_section(
            profile,
            min_coverage=self._llm_cfg.caller_geo_min_coverage,
            min_sample=self._llm_cfg.caller_geo_min_sample,
        )

        return self._prompt_tpl.format(
            caller=caller,
            sms_total=profile.get("sms_total", 0),
            unique_content=profile.get("unique_content", 0),
            dup_ratio=profile.get("dup_ratio", 0),
            top_content_ratio=profile.get("top_content_ratio", 0),
            similar_content_clusters=profile.get("similar_content_clusters", 0),
            similar_dup_ratio=profile.get("similar_dup_ratio", 0),
            top_similar_content_ratio=profile.get("top_similar_content_ratio", 0),
            callee_count=profile.get("callee_count") or "未知",
            unique_callee_ratio=profile.get("unique_callee_ratio") if profile.get("unique_callee_ratio") is not None else "未知",
            peak_5m=profile.get("sms_count_5m_max") or "未知",
            obfuscated_url_count=profile.get("obfuscated_url_count", 0),
            obfuscated_url_ratio=profile.get("obfuscated_url_ratio", 0),
            shared_url_sms_count=profile.get("max_url_or_domain_sms_count", 0),
            shared_url_caller_count=profile.get("max_url_or_domain_caller_count", 0),
            top_n=min(top_n, len(top_contents)),
            top_contents=formatted,
            geo_section=geo_section,
            geo_guidance=geo_guidance,
        )

    # ── LLM 结果 ────────────────────────────────────

    @staticmethod
    def _from_llm(llm_data: dict) -> CallerJudgment:
        if "risk_level" in llm_data:
            risk_level = sanitize_caller_risk_level(str(llm_data.get("risk_level")))
            label = caller_label_from_risk(risk_level)
        else:
            label = sanitize_caller_label(llm_data.get("label", "uncertain"))
            risk_level = caller_risk_from_label(label)
        category = sanitize_category(str(llm_data.get("category", "正常信息")))
        confidence = float(llm_data.get("confidence", 0.5))
        reason = str(llm_data.get("reason", "模型未给出理由"))
        return CallerJudgment(
            label=label,
            category=category,
            confidence=confidence,
            reason=reason,
            method="llm",
            risk_level=risk_level,
        )

    async def judge(
        self,
        caller: str,
        profile: dict,
        top_contents: list[dict],
        *,
        task_date=None,
        batch_id: int | None = None,
        scope: str = "caller_judge",
    ) -> CallerJudgment:
        data = await self.llm_client.complete(
            self._build_prompt(caller, profile, top_contents),
            max_tokens=self._llm_cfg.caller_max_tokens,
            attempts=self._llm_cfg.caller_attempts,
            scope=scope,
            caller=caller,
            content_hash=None,
            task_date=task_date,
            batch_id=batch_id,
        )
        return self._from_llm(data)


class CallerJudgeService:
    """Backward-compatible facade; new code should inject a concrete judge."""

    def __init__(self, rule_engine: CallerRuleEvaluator, llm_client: LLMClient | None, config: Settings):
        self.scene_mode = config.scene_mode
        if self.scene_mode in {"caller_llm", "full_llm"}:
            if llm_client is None:
                raise RuntimeError(f"{self.scene_mode} 模式缺少 LLM client")
            self._delegate = CallerLLMJudge(llm_client, config)
        else:
            self._delegate = CallerRuleJudge(rule_engine)
        self.rule_engine = self._delegate.rule_engine
        self.llm_client = self._delegate.llm_client

    def _build_prompt(self, caller: str, profile: dict, top_contents: list[dict]) -> str:
        if not isinstance(self._delegate, CallerLLMJudge):
            raise RuntimeError("号码规则研判不构建 LLM prompt")
        return self._delegate._build_prompt(caller, profile, top_contents)

    async def judge(
        self,
        caller: str,
        profile: dict,
        top_contents: list[dict],
        *,
        task_date=None,
        batch_id: int | None = None,
        scope: str = "caller_judge",
    ) -> CallerJudgment:
        return await self._delegate.judge(
            caller,
            profile,
            top_contents,
            task_date=task_date,
            batch_id=batch_id,
            scope=scope,
        )
