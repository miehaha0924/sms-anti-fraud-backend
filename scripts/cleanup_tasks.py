#!/usr/bin/env python3
"""清理孤立任务（数据库状态为 running 但内存中不存在）"""
import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import asyncio
from app.database import SessionLocal
from app.models.entities import DailyTask

async def cleanup_orphaned_tasks():
    async with SessionLocal() as session:
        from sqlalchemy import select
        result = await session.scalars(
            select(DailyTask).where(DailyTask.status == 'running')
        )
        tasks = result.all()

        if not tasks:
            print("没有需要清理的任务")
            return

        print(f"找到 {len(tasks)} 个孤立任务:")
        for task in tasks:
            print(f"  - {task.task_date} ({task.scene_mode}): status={task.status}, input_status={task.input_status}")

        for task in tasks:
            task.status = 'failed'
            print(f"已将 {task.task_date} 标记为 failed")

        await session.commit()
        print("清理完成!")

if __name__ == "__main__":
    asyncio.run(cleanup_orphaned_tasks())
