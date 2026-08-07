from contextlib import asynccontextmanager
from fastapi import FastAPI, Request
from starlette.middleware.cors import CORSMiddleware
from sqlalchemy import func, select
import asyncio
import time

from app.api import auth, external_evidence, ingest, mask, query, rules, task, worker_mode
from app.core.logging_config import setup_logging, get_logger
from app.database import SessionLocal
from app.models import CallerResult, DailyTask, SMSRecord, WorkerModeConfig
from app.services.workers import DayEndWorker, FileIngestWorker, NearlineWorker
from config.settings import settings

# 初始化日志
setup_logging()
logger = get_logger(__name__)

# Worker 实例 (可动态启停)
file_ingest_worker: FileIngestWorker | None = None
nearline_worker: NearlineWorker | None = None
day_end_worker: DayEndWorker | None = None
worker_task: asyncio.Task | None = None
worker_running = False  # Worker 当前运行状态


async def start_workers(mode: str) -> bool:
    """启动 Worker，返回是否成功"""
    global file_ingest_worker, nearline_worker, day_end_worker, worker_task, worker_running
    logger.info("========== 开始启动Worker ==========")
    logger.info(f"[启动参数] mode={mode}")
    try:
        logger.info("[启动中] 初始化 FileIngestWorker...")
        file_ingest_worker = FileIngestWorker(
            inbox=settings.data_inbox,
            scene_mode=None,
            stable_seconds=0,
        )
        logger.info("[启动中] 初始化 NearlineWorker...")
        nearline_worker = NearlineWorker(
            mode=None,
            poll_interval=3,
        )
        logger.info("[启动中] 初始化 DayEndWorker...")
        day_end_worker = DayEndWorker(
            poll_interval=30,
        )

        async def run_workers():
            global worker_running
            logger.info("=== Worker循环开始 ===")
            while worker_running:
                try:
                    loop_start = time.time()
                    logger.info("--- Worker循环开始执行 ---")

                    # 1. 文件摄入 - 处理完所有待处理文件
                    logger.info("[Step 1] 开始文件摄入...")
                    ingest_results = await file_ingest_worker.run_until_drained()
                    logger.info(f"[Step 1] 文件摄入完成, 共处理 {len(ingest_results)} 个文件")
                    for result in ingest_results:
                        if result.status == "failed":
                            logger.error(f"[Step 1] 文件摄入失败: {result.filename} -> {result.error}")
                        elif result.status == "skipped":
                            logger.debug(f"[Step 1] 文件跳过: {result.filename}")
                        else:
                            logger.info(f"[Step 1] 文件摄入成功: {result.filename} -> {result.status}")

                    # 2. 查询所有近线待处理的任务日期
                    logger.info("[Step 2] 查询近线待处理任务...")
                    async with SessionLocal() as session:
                        pending_tasks = await session.scalars(
                            select(DailyTask.task_date).where(
                                DailyTask.input_status.in_(["open", "closing"]),
                                DailyTask.nearline_status.in_(["pending", "running"]),
                            ).order_by(DailyTask.task_date)
                        )
                        task_dates = list(pending_tasks.all())
                    logger.info(f"[Step 2] 发现 {len(task_dates)} 个待处理任务: {task_dates}")

                    # 3. 对每个任务执行近线处理直到完成
                    for task_date in task_dates:
                        logger.info(f"[Step 3] 开始处理任务日期: {task_date}")
                        nearline_result = await nearline_worker.run_until_done(task_date)
                        logger.info(f"[Step 3] 任务 {task_date} 处理完成: processed_batches={nearline_result.processed_batches}, caller_results={nearline_result.caller_results}, finished={nearline_result.finished}")

                    # 4. 执行日终分析
                    logger.info("[Step 4] 开始日终分析...")
                    day_end_result = await day_end_worker.run_once()
                    if day_end_result.status == "done":
                        logger.info(f"[Step 4] 日终分析完成: {day_end_result.task_date}")
                    elif day_end_result.status == "skipped":
                        logger.debug("[Step 4] 无待处理的日终任务")
                    else:
                        logger.warning(f"[Step 4] 日终分析异常: status={day_end_result.status}")

                    loop_elapsed = time.time() - loop_start
                    logger.info(f"=== Worker循环执行完毕, 耗时 {loop_elapsed:.2f}s, 即将进入5秒等待 ===")

                except Exception as e:
                    logger.error(f"[ERROR] Worker执行异常: {e}", exc_info=True)
                await asyncio.sleep(5)

        worker_running = True
        worker_task = asyncio.create_task(run_workers())
        logger.info("后台Worker已启动")
        return True
    except Exception as e:
        logger.error(f"启动Worker失败: {e}")
        return False


async def stop_workers():
    """停止 Worker"""
    global file_ingest_worker, nearline_worker, day_end_worker, worker_task, worker_running
    logger.info("========== 收到停止Worker指令 ==========")
    worker_running = False
    if worker_task:
        logger.info("[停止中] 取消worker_task...")
        worker_task.cancel()
        try:
            await worker_task
        except asyncio.CancelledError:
            logger.info("[停止中] worker_task已成功取消")
        worker_task = None
    file_ingest_worker = None
    nearline_worker = None
    day_end_worker = None
    logger.info("========== Worker已完全停止 ==========")


async def reload_workers_if_needed():
    """检查配置是否变化，动态加载/停止 Worker"""
    global worker_running
    logger.debug("[配置检查] 开始检查auto_run配置...")
    try:
        async with SessionLocal() as session:
            config = await session.scalar(select(WorkerModeConfig).limit(1))
            auto_run = config.auto_run if config and hasattr(config, 'auto_run') else True
            mode = config.mode if config else "caller_llm"
    except Exception:
        logger.warning("[配置检查] 数据库表不存在，跳过Worker启动，稍后执行迁移")
        return

    logger.debug(f"[配置检查] 配置读取: auto_run={auto_run}, mode={mode}, 当前worker_running={worker_running}")

    should_run = auto_run

    if should_run and not worker_running:
        logger.info("[配置检查] 检测到 auto_run=True 且Worker未运行，准备启动...")
        await start_workers(mode)
    elif not should_run and worker_running:
        logger.info("[配置检查] 检测到 auto_run=False 且Worker正在运行，准备停止...")
        await stop_workers()
    elif worker_running:
        # 模式变更：先停止旧Worker，再启动新Worker
        logger.info(f"[配置检查] 检测到模式变更 {mode}，重启Worker...")
        await stop_workers()
        await start_workers(mode)


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("========================================")
    logger.info("应用启动中...")
    logger.info("[启动流程] 调用reload_workers_if_needed()...")
    await reload_workers_if_needed()
    logger.info("[启动流程] 应用启动完成，进入服务状态")
    yield
    logger.info("========================================")
    logger.info("应用关闭中...")
    logger.info("[关闭流程] 调用stop_workers()...")
    await stop_workers()
    logger.info("[关闭流程] 应用已关闭")


app = FastAPI(title="涉诈短信识别平台", version="0.1.0", lifespan=lifespan)

# 请求日志中间件
@app.middleware("http")
async def log_requests(request: Request, call_next):
    start_time = time.time()
    logger.info(f"==> {request.method} {request.url.path}")
    try:
        response = await call_next(request)
        elapsed = time.time() - start_time
        logger.info(f"<== {request.method} {request.url.path} - {response.status_code} ({elapsed:.3f}s)")
        return response
    except Exception as e:
        elapsed = time.time() - start_time
        logger.error(f"<XX {request.method} {request.url.path} - ERROR: {e} ({elapsed:.3f}s)")
        raise

app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=".*",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(task.router)
app.include_router(auth.router)
app.include_router(ingest.router)
app.include_router(mask.router)
app.include_router(worker_mode.router)
app.include_router(query.router)
app.include_router(rules.router)
app.include_router(external_evidence.router)


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/api/stats/overview")
async def stats_overview():
    async with SessionLocal() as session:
        total = await session.scalar(select(func.count(SMSRecord.id)))
        callers = await session.scalar(
            select(func.count(CallerResult.id)).where(CallerResult.is_intermediate.is_(False))
        )
        tasks = await session.scalar(select(func.count(DailyTask.id)))
        spam = await session.scalar(
            select(func.count(CallerResult.id)).where(
                CallerResult.is_intermediate.is_(False),
                CallerResult.label == "spam_sender",
            )
        )
        # 涉诈短信数：sms_label 为 "spam" 的短信
        fraud_sms = await session.scalar(
            select(func.count(SMSRecord.id)).where(SMSRecord.sms_label == "spam")
        )

        # 获取每日统计数据用于趋势图
        daily_stats_result = await session.execute(
            select(
                DailyTask.task_date,
                DailyTask.total_sms,
                DailyTask.total_callers,
                DailyTask.spam_callers,
            ).where(DailyTask.status == "finished").order_by(DailyTask.task_date)
        )
        daily_stats = daily_stats_result.all()

        items = [
            {
                "task_date": str(row.task_date),
                "total_sms": row.total_sms or 0,
                "fraud_sms_count": row.total_sms or 0,
                "fraud_caller_count": row.spam_callers or 0,
                "caller_count": row.total_callers or 0,
            }
            for row in daily_stats
        ]

        # 计算涉诈率
        fraud_sms_rate = (fraud_sms / total * 100) if total and fraud_sms else 0.0

        return {
            "total_sms": total or 0,
            "total_callers": callers or 0,
            "total_tasks": tasks or 0,
            "total_fraud_callers": spam or 0,
            "total_fraud_sms": fraud_sms or 0,
            "fraud_sms_rate": round(fraud_sms_rate, 2),
            "items": items,
        }
