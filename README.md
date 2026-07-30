# sms_detect

涉诈/垃圾短信识别平台，已实现三种研判模式、CSV 导入缓冲、5 分钟批次消费、PostgreSQL 状态机、日终分析和 FastAPI 查询接口。

当前架构、算法、证据卡、消融实验注入方式、Worker 信号、数据库、接口、运行方式和已知限制统一见 [docs/项目现状详细说明.md](docs/项目现状详细说明.md)。

## 三种模式

| 模式 | 单条短信 | 号码级 |
|---|---|---|
| `rule_only` | 规则 | 规则 |
| `caller_llm` | 规则 | 真实 LLM |
| `full_llm` | 真实 LLM 独立研判 | 真实 LLM 独立研判 |

默认推荐 `caller_llm`：单条全量处理无模型成本，模型只复核日终号码画像。

## 本地运行

在 PowerShell 的 Anaconda base 环境执行：

```powershell
python -m pip install -e ".[test]"
Copy-Item .env.example .env
docker compose up -d postgres
python -m alembic upgrade head
python scripts/seed_rules.py
python -m pytest -q
```

自动 worker 链路（文件导入、近线研判、日终分析通过 PostgreSQL 状态衔接）：

```powershell
$src = "D:\python_project_2026\sms_detect\data"
$tmp = "D:\python_project_2026\sms_detect\.tmp\sftp_inbox_full_test"
Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force $tmp
Copy-Item "$src\*.csv" $tmp

python scripts/run_file_ingest_worker.py --inbox $tmp --stable-seconds 0 --run-until-drained
python scripts/run_nearline_worker.py --task-date 2026-06-01 --mode rule_only --run-until-done
python scripts/run_day_end_worker.py --task-date 2026-06-01 --run-once
```

当前 `20260603_part*.csv` 只到 14:34:50；如果要验收 2026-06-03 自动关日，需要只在临时目录额外生成一份 23:55 后的收尾 CSV，不要修改 `data/` 原始样本。

生产常驻入口：

```powershell
python scripts/run_file_ingest_worker.py --inbox D:\sftp\sms_inbox --forever
python scripts/run_nearline_worker.py --mode caller_llm --forever
python scripts/run_day_end_worker.py --forever
```

`scripts/process_pending_batches.py` 和 `scripts/run_day_end_analysis.py` 仍保留兼容入口。

启动 API：

```powershell
python -m uvicorn app.main:app --host 0.0.0.0 --port 8001
```

主要接口：`GET /health`、`POST /api/tasks/{date}`、`POST /api/ingest/{date}`、`POST /api/tasks/{date}/finish`、`GET /api/callers`、`GET /api/rules`。

## 真实模型对比

确认 `.env.example` 中对应的 `LLM_*` 环境变量后执行：

```powershell
python scripts/compare_full_data.py --report reports/compare_report.md --detail reports/compare_detail.json
```

脚本对 3 份真实 CSV 全量执行三种模式，输出标签分布、两两迁移、差异样本、耗时和模型调用量。真实数据没有人工真值，因此不计算准确率。模型调用失败时脚本直接失败，不会回退到 mock 结果。
如外部接口中断，可在相同命令末尾增加 `--resume`，从已完成的方案×文件分片继续。
