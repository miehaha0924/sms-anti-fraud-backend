"""初始化默认用户 - 可直接运行

注意：建议通过数据库管理工具直接创建用户，确保安全性。
此脚本仅用于开发环境快速初始化。
"""
from __future__ import annotations

import sys
import os

# 添加 backend 目录到 path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

import asyncio
from sqlalchemy import select

from app.core.auth import hash_password
from app.database import SessionLocal
from app.models import User


async def init_default_user():
    """创建默认管理员用户"""
    admin_username = os.getenv("ADMIN_USERNAME", "admin")
    admin_password = os.getenv("ADMIN_PASSWORD", "")

    if not admin_password:
        print("请设置 ADMIN_PASSWORD 环境变量后重试")
        return

    async with SessionLocal() as session:
        existing = await session.scalar(select(User).where(User.username == admin_username))
        if existing:
            print(f"管理员用户 {admin_username} 已存在")
            return

        admin = User(
            username=admin_username,
            password_hash=hash_password(admin_password),
            role="admin"
        )
        session.add(admin)
        await session.commit()
        print(f"管理员用户创建成功: {admin_username}")


if __name__ == "__main__":
    asyncio.run(init_default_user())
