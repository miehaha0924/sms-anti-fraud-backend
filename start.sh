#!/bin/bash
# 设置时区为上海
export TZ=Asia/Shanghai
ln -snf /usr/share/zoneinfo/Asia/Shanghai /etc/localtime
echo Asia/Shanghai > /etc/timezone

# 启动时自动创建数据库表
python -c "
import asyncio
import os
os.environ['TZ'] = 'Asia/Shanghai'
from app.database import engine, SessionLocal
from app.models import Base, User
from app.core.auth import hash_password
from sqlalchemy import select, delete

async def init_db():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    print('Database tables created successfully')

    async with SessionLocal() as session:
        admin_username = os.getenv('ADMIN_USERNAME')
        admin_password = os.getenv('ADMIN_PASSWORD')
        viewer_username = os.getenv('VIEWER_USERNAME')
        viewer_password = os.getenv('VIEWER_PASSWORD')

        # 删除旧用户
        await session.execute(delete(User))
        await session.commit()

        # 创建管理员
        admin = User(username=admin_username, password_hash=hash_password(admin_password), role='admin')
        session.add(admin)
        print(f'Created admin user: {admin_username}')

        # 创建查看者
        viewer = User(username=viewer_username, password_hash=hash_password(viewer_password), role='viewer')
        session.add(viewer)
        print(f'Created viewer user: {viewer_username}')

        await session.commit()

        # 验证
        result = await session.scalars(select(User))
        users = result.all()
        print(f'Total users: {len(users)}')

asyncio.run(init_db())
"

# 启动应用
exec uvicorn app.main:app --host 0.0.0.0 --port 8000
