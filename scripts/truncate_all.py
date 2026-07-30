"""清空数据库所有表的数据（TRUNCATE）"""
import asyncio
from app.database import engine
from sqlalchemy import text


async def truncate_all_tables():
    """清空所有表的数据"""
    async with engine.begin() as conn:
        # 获取所有表名
        result = await conn.execute(text("SHOW TABLES"))
        tables = [row[0] for row in result.fetchall()]

        if not tables:
            print("数据库中没有表")
            return

        print(f"发现 {len(tables)} 张表:")
        for t in tables:
            print(f"  - {t}")
        print()

        # 禁用外键检查
        await conn.execute(text("SET FOREIGN_KEY_CHECKS = 0"))

        for table in tables:
            try:
                await conn.execute(text(f"TRUNCATE TABLE `{table}`"))
                print(f"已清空: {table}")
            except Exception as e:
                print(f"清空 {table} 失败: {e}")

        # 启用外键检查
        await conn.execute(text("SET FOREIGN_KEY_CHECKS = 1"))

    print("\n所有表数据已清空！")


async def delete_all_tables():
    """删除所有表（谨慎使用）"""
    async with engine.begin() as conn:
        result = await conn.execute(text("SHOW TABLES"))
        tables = [row[0] for row in result.fetchall()]

        if not tables:
            print("数据库中没有表")
            return

        print(f"发现 {len(tables)} 张表，将全部删除！")
        for t in tables:
            print(f"  - {t}")
        print()

        # 删除所有表（倒序，避免外键依赖问题）
        for table in reversed(tables):
            try:
                await conn.execute(text(f"DROP TABLE IF EXISTS `{table}`"))
                print(f"已删除: {table}")
            except Exception as e:
                print(f"删除 {table} 失败: {e}")

    print("\n所有表已删除！请重新初始化数据库。")


if __name__ == "__main__":
    print("=" * 50)
    print("数据库清空工具")
    print("=" * 50)
    print()
    print("选项:")
    print("  1. 清空所有表数据（TRUNCATE，保留表结构）")
    print("  2. 删除所有表（DROP，慎用！）")
    print("  3. 退出")
    print()

    choice = input("请选择 (1/2/3): ").strip()

    if choice == "1":
        print("\n即将清空所有表数据...")
        confirm = input("确认执行? (yes/no): ").strip().lower()
        if confirm == "yes":
            asyncio.run(truncate_all_tables())
        else:
            print("已取消")
    elif choice == "2":
        print("\n警告: 将删除所有表！")
        confirm = input("确认执行? (yes): ").strip().lower()
        if confirm == "yes":
            asyncio.run(delete_all_tables())
        else:
            print("已取消")
    else:
        print("已退出")
