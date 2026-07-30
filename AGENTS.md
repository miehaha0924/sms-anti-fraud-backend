# sms_detect — Agent 指南

涉诈短信识别平台本地开发说明。当前架构、算法、业务表结构和运行限制见 `项目现状详细说明.md`。

## PostgreSQL 容器

项目使用本机已有的 **PostgreSQL 17 Alpine** 镜像，通过 Docker Compose 启动涉诈短信业务库。

| 项 | 值 |
|---|---|
| 容器名 | `sms_detect_postgres` |
| 镜像 | `postgres:17-alpine` |
| 数据库名 | `sms_detect` |
| 用户名 | `sms_detect` |
| 密码 | `sms_detect_dev`（开发默认，生产请修改） |
| 端口 | `5433`（主机映射，避免与本机 `5432` 冲突；可用 `POSTGRES_PORT` 覆盖） |
| 数据卷 | `sms_detect_pgdata` |
| 时区 | `Asia/Shanghai` |

### 常用命令

```bash
# 启动数据库（后台）
docker compose up -d postgres

# 查看状态 / 健康检查
docker compose ps
docker compose logs -f postgres

# 停止（保留数据）
docker compose stop postgres

# 停止并删除容器（数据卷保留）
docker compose down

# 连库（需本机已安装 psql）
docker compose exec postgres psql -U sms_detect -d sms_detect
```

### 连接串

复制 `.env.example` 为 `.env` 后使用：

```env
DATABASE_URL=postgresql+asyncpg://sms_detect:sms_detect_dev@localhost:5433/sms_detect
```

原生客户端：

```text
postgresql://sms_detect:sms_detect_dev@localhost:5433/sms_detect
```

### 说明

- 容器首次启动只创建数据库，业务表通过 `python -m alembic upgrade head` 创建和升级。
- 当前已经包含导入缓冲、研判结果、规则配置和日终分析相关迁移。

## 项目结构（当前）

```text
sms_detect/
├── docker-compose.yml
├── .env.example
├── app/                     # FastAPI、核心算法、ORM、服务和 Worker
├── config/                  # 规则、Prompt 和种子配置
├── alembic/                 # 数据库迁移
├── data/                    # CSV 样本数据
├── scripts/                 # 导入、Worker、回放和测试脚本
├── tests/                   # 单元、集成和端到端测试
└── 项目现状详细说明.md
```

## 开发约定

- 数据库版本：**PostgreSQL 15+**（容器固定 17）
- ORM / 迁移：SQLAlchemy 2 + Alembic
- 业务表和运行语义以当前 Alembic 迁移、ORM 及 `项目现状详细说明.md` 为准

## 样本数据

`data/` 目录含按日期拆分的 CSV 样本，字段为 `时间,主叫号码,被叫号码,短信内容`。可使用文件导入 Worker、`scripts/import_csv_to_pg.py` 或测试脚本导入。

### OpenAI SDK（Python）


```python
from openai import OpenAI

client = OpenAI(
    base_url="http://120.245.159.46:10003/v1",
    api_key="",  # 服务端不校验，SDK 要求非 None 时可传空字符串
)

response = client.chat.completions.create(
    model="google/gemma-4-26B-A4B-it",
    messages=[{"role": "user", "content": "你好"}],
    max_tokens=50,
)

print(response.choices[0].message.content)
```

### 环境变量（建议）

应用层可统一为：

```env
LLM_API_BASE=http://120.245.159.46:10003/v1
LLM_API_KEY=
LLM_MODEL=google/gemma-4-26B-A4B-it
```

OpenAI SDK 对应关系：

| 环境变量 | SDK 参数 |
|---|---|
| `LLM_API_BASE` | `OpenAI(base_url=...)` |
| `LLM_API_KEY` | `OpenAI(api_key=...)`，留空即可 |
| `LLM_MODEL` | `chat.completions.create(model=...)` |


需要用python环境进行测试的时候使用powershell的annconda中的base环境
