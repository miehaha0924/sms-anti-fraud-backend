FROM python:3.11-slim

WORKDIR /app

# 安装系统依赖
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    default-libmysqlclient-dev \
    pkg-config \
    && rm -rf /var/lib/apt/lists/*

# 安装 Python 依赖
COPY pyproject.toml .
RUN pip install --no-cache-dir \
    fastapi uvicorn pydantic pydantic-settings python-multipart \
    python-jose[cryptography] passlib bcrypt cryptography sqlalchemy aiomysql alembic \
    httpx openai PyYAML python-dotenv tenacity

# 复制应用代码
COPY app/ app/
COPY config/ config/
COPY alembic.ini .

# 健康检查
HEALTHCHECK --interval=30s --timeout=10s --start-period=5s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health')" || exit 1

# 复制启动脚本
COPY start.sh .
RUN chmod +x start.sh

EXPOSE 8000

CMD ["./start.sh"]
