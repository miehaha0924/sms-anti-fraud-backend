from __future__ import annotations

import argparse
import asyncio
import csv
import json
import time
from collections import Counter
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from app.core.hasher import SIMHASH_DISTANCE_THRESHOLD, content_hash
from app.core.llm_client import LLMClient
from app.core.preprocessor import normalize_text
from app.services.factory import build_pipeline
from app.utils.csv_reader import interval_batches, read_csv
from config.settings import settings


ROOT = Path(__file__).parents[1]
DATA_FILES = [ROOT / "data" / "数据提供.csv", ROOT / "data" / "需求数据.csv", ROOT / "data" / "短信（含链接）.csv"]
MODES = ("rule_only", "caller_llm", "full_llm")


def physical_rows(path: Path) -> int:
    with path.open("r", encoding="utf-8-sig", newline="") as file:
        return sum(1 for _ in csv.DictReader(file))


def caller_dict(row) -> dict:
    return {
        "label": row.label,
        "category": row.category,
        "method": row.method,
        "reason": row.reason,
        "sms_total": row.profile["sms_total"],
        "unique_content": row.profile["unique_content"],
        "similar_content_clusters": row.profile["similar_content_clusters"],
        "similar_dup_ratio": row.profile["similar_dup_ratio"],
        "spam_ratio": row.profile["spam_ratio"],
        "callee_count": row.profile["callee_count"],
        "unique_callee_ratio": row.profile["unique_callee_ratio"],
        "risk_keyword_sms_ratio": row.profile["risk_keyword_sms_ratio"],
        "top_content": row.evidence["top_similar_contents"][0]["content"] if row.evidence["top_similar_contents"] else "",
    }


async def run_file(mode: str, path: Path, client: LLMClient | None, partial_path: Path, concurrency: int) -> dict:
    rows = read_csv(path)
    batches = interval_batches(rows, 300)
    pipeline = await build_pipeline(mode, llm_client=client)
    partial = {}
    if partial_path.exists():
        loaded = json.loads(partial_path.read_text(encoding="utf-8"))
        if loaded.get("mode") == mode and loaded.get("filename") == path.name:
            partial = loaded
    pipeline.cache.restore(partial.get("contents", {}))
    started = time.perf_counter()
    task_date = rows[0].receive_time.date()
    for batch_index, batch in enumerate(batches, 1):
        try:
            await pipeline.process_batch(batch, task_date)
        except RuntimeError:
            partial_path.write_text(json.dumps({"mode": mode, "filename": path.name, "contents": pipeline.cache.export(), "callers": partial.get("callers", {})}, ensure_ascii=False), encoding="utf-8")
            raise
        if batch_index % 50 == 0:
            partial_path.write_text(json.dumps({"mode": mode, "filename": path.name, "contents": pipeline.cache.export(), "callers": partial.get("callers", {})}, ensure_ascii=False), encoding="utf-8")
            print(f"  {path.name}: {batch_index}/{len(batches)} 批", flush=True)
    partial_callers = {}
    if partial:
        partial_callers = partial.get("callers", {})
    all_callers = pipeline.aggregator.all_callers()
    remaining = [caller for caller in all_callers if caller not in partial_callers]
    failed_callers = []
    scheduling_batch_size = max(concurrency * 10, 25)
    for offset in range(0, len(remaining), scheduling_batch_size):
        group = remaining[offset : offset + scheduling_batch_size]
        outcomes = await asyncio.gather(
            *(pipeline.judge_callers(task_date, [caller]) for caller in group),
            return_exceptions=True,
        )
        for caller, outcome in zip(group, outcomes):
            if isinstance(outcome, BaseException):
                failed_callers.append(caller)
                print(f"  {path.name}: 号码 {caller} 失败: {type(outcome).__name__}", flush=True)
            else:
                row = outcome[0]
                partial_callers[row.caller] = caller_dict(row)
        partial_path.write_text(json.dumps({"mode": mode, "filename": path.name, "contents": pipeline.cache.export(), "callers": partial_callers}, ensure_ascii=False), encoding="utf-8")
        print(f"  {path.name}: 号码 {len(partial_callers)}/{len(all_callers)}", flush=True)
    if failed_callers:
        raise RuntimeError(f"{path.name} 仍有 {len(failed_callers)} 个号码未获得 LLM 结果: {failed_callers}")
    elapsed = time.perf_counter() - started

    sms_results = []
    for row in rows:
        result = pipeline.cache.peek(content_hash(normalize_text(row.content)))
        if result is None:
            raise RuntimeError("存在未研判的短信")
        sms_results.append({"label": result.sms_label, "category": result.sms_category, "method": result.sms_method})
    callers = {caller: partial_callers[caller] for caller in all_callers}
    partial_path.unlink(missing_ok=True)
    cache_stats = pipeline.cache.stats()
    return {
        "physical_rows": physical_rows(path),
        "valid_rows": len(rows),
        "batches": len(batches),
        "elapsed_seconds": round(elapsed, 3),
        "llm_calls": cache_stats["llm_results"] + sum(item["method"] == "llm" for item in callers.values()),
        "llm_fallbacks": cache_stats["llm_fallback_results"],
        "cache": cache_stats,
        "sms": sms_results,
        "callers": callers,
    }


def counts(items: list[dict] | dict[str, dict], field: str) -> Counter:
    values = items.values() if isinstance(items, dict) else items
    return Counter(item[field] for item in values)


def paired_counts(left: list[dict] | dict[str, dict], right: list[dict] | dict[str, dict], field: str) -> Counter:
    if isinstance(left, dict):
        if set(left) != set(right):
            raise RuntimeError("号码集合不一致")
        return Counter((left[key][field], right[key][field]) for key in left)
    if len(left) != len(right):
        raise RuntimeError("短信记录数不一致")
    return Counter((a[field], b[field]) for a, b in zip(left, right))


def total_mode(results: dict, mode: str, section: str, field: str) -> Counter:
    result = Counter()
    for filename in results["results"][mode]:
        result.update(counts(results["results"][mode][filename][section], field))
    return result


def pair_total(results: dict, left_mode: str, right_mode: str, section: str, field: str) -> Counter:
    result = Counter()
    for filename in results["results"][left_mode]:
        result.update(paired_counts(results["results"][left_mode][filename][section], results["results"][right_mode][filename][section], field))
    return result


def format_count(counter: Counter, label: str, total: int) -> str:
    value = counter.get(label, 0)
    return f"{value} ({value / total:.1%})"


def changed(counter: Counter) -> int:
    return sum(value for (left, right), value in counter.items() if left != right)


def sms_difference_samples(results: dict, limit: int = 18) -> list[tuple]:
    samples = []
    seen = set()
    for path in DATA_FILES:
        filename = path.name
        rows = read_csv(path)
        rule = results["results"]["rule_only"][filename]["sms"]
        full = results["results"]["full_llm"][filename]["sms"]
        for row, left, right in zip(rows, rule, full):
            key = (normalize_text(row.content), left["label"], right["label"])
            if left["label"] != right["label"] and key not in seen:
                seen.add(key)
                samples.append((filename, f"{left['label']}/{left['category']} → {right['label']}/{right['category']}", (row.content or "")[:100].replace("|", "｜")))
            if len(samples) >= limit:
                return samples
    return samples


def caller_difference_samples(results: dict, limit: int = 18) -> list[tuple]:
    samples = []
    for path in DATA_FILES:
        filename = path.name
        rule = results["results"]["rule_only"][filename]["callers"]
        caller_llm = results["results"]["caller_llm"][filename]["callers"]
        full = results["results"]["full_llm"][filename]["callers"]
        for caller in rule:
            labels = (rule[caller]["label"], caller_llm[caller]["label"], full[caller]["label"])
            if len(set(labels)) > 1:
                samples.append((filename, caller, rule[caller]["sms_total"], " → ".join(labels), rule[caller]["top_content"][:80].replace("|", "｜")))
            if len(samples) >= limit:
                return samples
    return samples


def build_report(results: dict, detail_name: str = "reports/compare_detail.json") -> str:
    total_sms = sum(results["results"]["rule_only"][path.name]["valid_rows"] for path in DATA_FILES)
    total_callers = sum(len(results["results"]["rule_only"][path.name]["callers"]) for path in DATA_FILES)
    lines = [
        "# 三种方案真实数据全量测试对比",
        "",
        f"生成时间：{results['generated_at']}（Asia/Shanghai）",
        "",
        "## 测试口径",
        "",
        f"- 输入为 `data/` 下 3 份真实 CSV，共 {total_sms} 条有效短信、{total_callers} 个日内号码；未加入 mock 数据。",
        "- 每份 CSV 作为独立自然日，按 5 分钟窗口顺序回放；内容缓存和号码画像按日重建。",
        "- 真实模型接口：`%s`；模型：`%s`；并发设置（含断点重试）：%s。" % (results["api_base"], results["model"], " → ".join(map(str, results.get("concurrency_history", [results["concurrency"]])))),
        f"- SimHash 相似证据定义为海明距离不超过 {SIMHASH_DISTANCE_THRESHOLD}：短信规则使用相似变体的真实出现次数，号码规则和号码 LLM 使用相似簇集中度与簇 Top N。",
        "- `full_llm` 的短信和号码结果均由模型独立输出，不传入规则预判或关键词命中；单条短信提供日内 SimHash 相似原文及真实出现次数。",
        "- 被叫为空时相关指标保持未知且不参与规则；被叫存在时，风险关键词与多被叫扩散的组合可直接触发号码硬规则。",
        "- 单条首次请求失败后，使用精简但仍含短信原文和相似文本的 prompt 重试，并以 `llm_fallback` 单独计数。",
        "- 真实数据没有人工真值，本报告不计算准确率或误报率，只比较三个方案的输出分布和相互差异。",
        "",
        "## 数据覆盖",
        "",
        "| 文件 | CSV 物理行 | 有效导入 | 含被叫记录 | 跳过空主叫 | 5分钟批次 | 归一化唯一内容 | 号码数 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for path in DATA_FILES:
        item = results["results"]["rule_only"][path.name]
        callee_rows = sum(bool(row.callee) for row in read_csv(path))
        lines.append(f"| {path.name} | {item['physical_rows']} | {item['valid_rows']} | {callee_rows} | {item['physical_rows'] - item['valid_rows']} | {item['batches']} | {item['cache']['unique_contents']} | {len(item['callers'])} |")

    lines.extend([
        "",
        "## SimHash 与被叫证据实际覆盖",
        "",
        "下表按号码分别聚类后汇总；同一内容跨号码出现时会分别计数。",
        "",
        "| 文件 | 号码内 MD5 内容数 | SimHash 簇数 | 合并变体数 | 受影响号码 | 最大单号收敛 | 有被叫画像号码 | 相似硬判 | 被叫扩散硬判 |",
        "|---|---:|---:|---:|---:|---|---:|---:|---:|",
    ])
    for path in DATA_FILES:
        callers = results["results"]["rule_only"][path.name]["callers"]
        exact = sum(item["unique_content"] for item in callers.values())
        clusters = sum(item["similar_content_clusters"] for item in callers.values())
        affected = sum(item["unique_content"] > item["similar_content_clusters"] for item in callers.values())
        largest_caller, largest = max(
            callers.items(),
            key=lambda pair: pair[1]["unique_content"] - pair[1]["similar_content_clusters"],
        )
        largest_text = f"{largest_caller}: {largest['unique_content']}→{largest['similar_content_clusters']}"
        callee_profiles = sum(item["callee_count"] is not None for item in callers.values())
        similar_hard = sum(item["reason"].startswith("风险关键词短信占比") for item in callers.values())
        callee_hard = sum("个不同被叫批量发送" in item["reason"] for item in callers.values())
        lines.append(f"| {path.name} | {exact} | {clusters} | {exact - clusters} | {affected} | {largest_text} | {callee_profiles} | {similar_hard} | {callee_hard} |")

    lines.extend(["", "## 资源开销", "", "| 方案 | LLM 研判数 | 原文超时后证据降级数 | 全量耗时 | 短信 LLM 介入 | 号码 LLM 介入 |", "|---|---:|---:|---:|---|---|"])
    for mode in MODES:
        items = results["results"][mode].values()
        calls = sum(item["llm_calls"] for item in items)
        fallbacks = sum(item.get("llm_fallbacks", 0) for item in results["results"][mode].values())
        elapsed = sum(item["elapsed_seconds"] for item in items)
        lines.append(f"| `{mode}` | {calls} | {fallbacks} | {elapsed:.2f}s | {'是' if mode == 'full_llm' else '否'} | {'否' if mode == 'rule_only' else '是'} |")

    lines.extend(["", "## 短信级结果分布", "", "| 方案 | spam | normal | uncertain | 催收 | 营销 | 诈骗 | 骚扰 | 通知 | 正常 | 非标准类别 |", "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"])
    for mode in MODES:
        labels = total_mode(results, mode, "sms", "label")
        categories = total_mode(results, mode, "sms", "category")
        invalid_categories = sum(value for key, value in categories.items() if key not in {"催收", "营销", "诈骗", "骚扰", "通知", "正常"})
        lines.append(f"| `{mode}` | {format_count(labels, 'spam', total_sms)} | {format_count(labels, 'normal', total_sms)} | {format_count(labels, 'uncertain', total_sms)} | {categories['催收']} | {categories['营销']} | {categories['诈骗']} | {categories['骚扰']} | {categories['通知']} | {categories['正常']} | {invalid_categories} |")

    lines.extend(["", "## 号码级结果分布", "", "| 方案 | spam_sender | normal_sender | uncertain |", "|---|---:|---:|---:|"])
    for mode in MODES:
        labels = total_mode(results, mode, "callers", "label")
        lines.append(f"| `{mode}` | {format_count(labels, 'spam_sender', total_callers)} | {format_count(labels, 'normal_sender', total_callers)} | {format_count(labels, 'uncertain', total_callers)} |")

    lines.extend(["", "## 两两差异汇总", "", "| 层级 | 方案对比 | 不同结果数 | 差异占比 |", "|---|---|---:|---:|"])
    pairs = (("rule_only", "caller_llm"), ("rule_only", "full_llm"), ("caller_llm", "full_llm"))
    pair_cache = {}
    for section, total in (("sms", total_sms), ("callers", total_callers)):
        for left, right in pairs:
            matrix = pair_total(results, left, right, section, "label")
            pair_cache[(section, left, right)] = matrix
            diff = changed(matrix)
            lines.append(f"| {'短信' if section == 'sms' else '号码'} | `{left}` vs `{right}` | {diff} | {diff / total:.1%} |")

    lines.extend(["", "## 标签迁移明细（仅列出发生变化的迁移）", "", "| 层级 | 方案对比 | 左标签 → 右标签 | 条数 |", "|---|---|---|---:|"])
    for (section, left, right), matrix in pair_cache.items():
        for (from_label, to_label), value in matrix.most_common():
            if from_label != to_label:
                lines.append(f"| {'短信' if section == 'sms' else '号码'} | `{left}` vs `{right}` | {from_label} → {to_label} | {value} |")

    lines.extend(["", "## 分文件差异", "", "| 文件 | rule/caller 短信差异 | rule/full 短信差异 | rule/caller 号码差异 | rule/full 号码差异 | caller/full 号码差异 |", "|---|---:|---:|---:|---:|---:|"])
    for path in DATA_FILES:
        filename = path.name
        mode_data = results["results"]
        values = [
            changed(paired_counts(mode_data["rule_only"][filename]["sms"], mode_data["caller_llm"][filename]["sms"], "label")),
            changed(paired_counts(mode_data["rule_only"][filename]["sms"], mode_data["full_llm"][filename]["sms"], "label")),
            changed(paired_counts(mode_data["rule_only"][filename]["callers"], mode_data["caller_llm"][filename]["callers"], "label")),
            changed(paired_counts(mode_data["rule_only"][filename]["callers"], mode_data["full_llm"][filename]["callers"], "label")),
            changed(paired_counts(mode_data["caller_llm"][filename]["callers"], mode_data["full_llm"][filename]["callers"], "label")),
        ]
        lines.append(f"| {filename} | {' | '.join(map(str, values))} |")

    lines.extend(["", "## 短信差异样本（rule_only → full_llm）", "", "| 文件 | 标签/类别迁移 | 短信内容（截断） |", "|---|---|---|"])
    for filename, transition, content in sms_difference_samples(results):
        lines.append(f"| {filename} | {transition} | {content} |")

    lines.extend(["", "## 号码差异样本", "", "| 文件 | 主叫 | 短信数 | rule → caller_llm → full_llm | 高频内容（截断） |", "|---|---|---:|---|---|"])
    for filename, caller, sms_total, labels, content in caller_difference_samples(results):
        lines.append(f"| {filename} | {caller} | {sms_total} | {labels} | {content} |")

    sms_rule_full = pair_cache[("sms", "rule_only", "full_llm")]
    sms_rule_caller = pair_cache[("sms", "rule_only", "caller_llm")]
    caller_rule_caller = pair_cache[("callers", "rule_only", "caller_llm")]
    caller_caller_full = pair_cache[("callers", "caller_llm", "full_llm")]

    full_labels = total_mode(results, "full_llm", "sms", "label")
    rule_labels = total_mode(results, "rule_only", "sms", "label")
    full_cats = total_mode(results, "full_llm", "sms", "category")
    invalid_cats = sum(v for k, v in full_cats.items() if k not in {"催收", "营销", "诈骗", "骚扰", "通知", "正常"})

    lines.extend([
        "",
        "## 结果解读",
        "",
        f"- `rule_only` 与 `caller_llm` 的短信级差异为 {changed(sms_rule_caller)} 条（预期为 0，因两者单条短信都只走规则）。",
        f"- `full_llm` 相对 `rule_only` 改变了 {changed(sms_rule_full)} 条短信结果，具体方向以上述迁移矩阵为准。",
        f"- `caller_llm` 相对纯规则改变了 {changed(caller_rule_caller)} 个号码结果；`full_llm` 与 `caller_llm` 又有 {changed(caller_caller_full)} 个号码不同。",
        f"- `full_llm` 返回了 {invalid_cats} 条非标准短信类别（生产版本已增加枚举校验，会自动归为「正常」）。" if invalid_cats else "- `full_llm` 的短信类别全部在标准枚举范围内。",
        f"- `full_llm` 的 spam 占比为 {full_labels.get('spam', 0) / total_sms:.1%}，规则模式为 {rule_labels.get('spam', 0) / total_sms:.1%}。" if total_sms else "",
        "- 未经人工抽样复核前，不能根据某方案输出更多或更少的垃圾标签判断优劣。生产决策应从差异样本中分层抽样标注，再评估误伤和漏检。",
        "",
        f"逐条结果见 `{detail_name}`。",
        "",
    ])
    return "\n".join(lines)


async def run_all(detail_path: Path, report_path: Path, resume: bool = False, selected_mode: str | None = None, concurrency: int | None = None) -> None:
    run_concurrency = concurrency or settings.llm.concurrency
    llm_config = replace(settings.llm, concurrency=run_concurrency)
    if resume and detail_path.exists():
        output = json.loads(detail_path.read_text(encoding="utf-8"))
        if output["api_base"] != settings.llm.api_base or output["model"] != settings.llm.model:
            raise ValueError("续跑明细中的模型配置与当前配置不一致")
        history = output.setdefault("concurrency_history", [output["concurrency"]])
        if run_concurrency != history[-1]:
            history.append(run_concurrency)
    else:
        output = {
            "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "api_base": settings.llm.api_base,
            "model": settings.llm.model,
            "concurrency": run_concurrency,
            "concurrency_history": [run_concurrency],
            "results": {},
        }
    for mode in MODES:
        if selected_mode and mode != selected_mode:
            continue
        print(f"开始 {mode}", flush=True)
        client = LLMClient(llm_config) if mode != "rule_only" else None
        output["results"].setdefault(mode, {})
        for path in DATA_FILES:
            if path.name in output["results"][mode]:
                print(f"  跳过已完成 {path.name}", flush=True)
                continue
            print(f"  开始 {path.name}", flush=True)
            partial_path = detail_path.with_name(f"{detail_path.stem}.{mode}.{path.stem}.partial.json")
            output["results"][mode][path.name] = await run_file(mode, path, client, partial_path, run_concurrency)
            detail_path.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
            item = output["results"][mode][path.name]
            print(f"  完成 {path.name}: {item['valid_rows']} 条, {item['llm_calls']} 次 LLM, {item['elapsed_seconds']:.2f}s", flush=True)
    detail_path.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
    complete = all(mode in output["results"] and all(path.name in output["results"][mode] for path in DATA_FILES) for mode in MODES)
    if complete:
        output["generated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        detail_path.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
        report_path.write_text(build_report(output, detail_path.name), encoding="utf-8")
        print(f"完成：{report_path}", flush=True)
    else:
        print("指定模式已完成；其余模式尚未齐全，暂不生成总报告。", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="三种方案对三份真实 CSV 做全量对比")
    parser.add_argument("--detail", type=Path, default=Path("reports/compare_detail.json"))
    parser.add_argument("--report", type=Path, default=Path("reports/compare_report.md"))
    parser.add_argument("--resume", action="store_true", help="从已落盘的方案×文件分片继续")
    parser.add_argument("--mode", choices=MODES, help="只运行指定模式")
    parser.add_argument("--concurrency", type=int, help="覆盖本次模型并发数，适合接口限流时断点续跑")
    args = parser.parse_args()
    asyncio.run(run_all(args.detail, args.report, args.resume, args.mode, args.concurrency))


if __name__ == "__main__":
    main()
