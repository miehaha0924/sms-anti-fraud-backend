"""将 data/_source_csv/*.csv 转为 主叫|地点|被叫|触发策略|时间|内容，并按日均分为 3 个 CSV。"""

from __future__ import annotations

import csv
from collections import defaultdict
from datetime import datetime
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parents[1] / "data"
ARCHIVE_DIR = DATA_DIR / "_source_csv"
HEADER = ["主叫", "地点", "被叫", "触发策略", "时间", "内容"]


def _load_source_csvs() -> tuple[
    dict[str, list[tuple[datetime, list[str]]]],
    list[tuple[str, int, str]],
]:
    records_by_day: dict[str, list[tuple[datetime, list[str]]]] = defaultdict(list)
    skipped: list[tuple[str, int, str]] = []

    sources = sorted(ARCHIVE_DIR.glob("*.csv"))
    if not sources:
        sources = sorted(DATA_DIR.glob("*.csv"))
        # 排除已生成的 part 文件
        sources = [p for p in sources if "_part" not in p.name]

    for path in sources:
        with path.open("r", encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh)
            for i, row in enumerate(reader, start=2):
                t = (row.get("时间") or "").strip()
                caller = (row.get("主叫号码") or "").strip()
                callee = (row.get("被叫号码") or "").strip()
                content = (row.get("短信内容") or "").strip()
                content = (
                    content.replace("\r\n", " ")
                    .replace("\n", " ")
                    .replace("\r", " ")
                )
                try:
                    dt = datetime.strptime(t[:19], "%Y-%m-%d %H:%M:%S")
                except ValueError:
                    skipped.append((path.name, i, t[:80]))
                    continue
                day = dt.strftime("%Y-%m-%d")
                # 源 CSV 无地点/触发策略，留空
                fields = [
                    caller,
                    "",
                    callee,
                    "",
                    dt.strftime("%Y-%m-%d %H:%M:%S"),
                    content,
                ]
                records_by_day[day].append((dt, fields))
    return records_by_day, skipped


def _write_csv(path: Path, rows: list[list[str]]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh, delimiter="|", quoting=csv.QUOTE_MINIMAL, lineterminator="\n")
        writer.writerow(HEADER)
        writer.writerows(rows)


def main() -> None:
    ARCHIVE_DIR.mkdir(exist_ok=True)
    records_by_day, skipped = _load_source_csvs()

    # 若源文件仍在 data 根目录，归档
    for path in list(DATA_DIR.glob("*.csv")):
        if "_part" in path.name:
            continue
        dest = ARCHIVE_DIR / path.name
        if dest.exists():
            dest.unlink()
        path.rename(dest)

    # 清理旧的 txt / part 输出
    for path in list(DATA_DIR.glob("*_part*.txt")) + list(DATA_DIR.glob("*_part*.csv")):
        path.unlink()

    summary: list[str] = []
    for day in sorted(records_by_day):
        items = records_by_day[day]
        items.sort(key=lambda x: x[0])
        n = len(items)
        sizes = [n // 3] * 3
        for i in range(n % 3):
            sizes[i] += 1

        start = 0
        day_tag = day.replace("-", "")
        for part, size in enumerate(sizes, start=1):
            chunk = items[start : start + size]
            start += size
            out_name = f"{day_tag}_part{part}.csv"
            out_path = DATA_DIR / out_name
            _write_csv(out_path, [fields for _, fields in chunk])
            if chunk:
                t0 = chunk[0][0].strftime("%H:%M:%S")
                t1 = chunk[-1][0].strftime("%H:%M:%S")
            else:
                t0 = t1 = "-"
            summary.append(f"{out_name}: count={len(chunk)} time={t0}~{t1}")

    report = "\n".join(
        [
            "SKIPPED:",
            *[str(s) for s in skipped],
            "",
            "OUTPUT:",
            *summary,
            "",
            f"TOTAL_DAYS={len(records_by_day)} "
            f"TOTAL_ROWS={sum(len(v) for v in records_by_day.values())}",
        ]
    )
    print(report)


if __name__ == "__main__":
    main()
