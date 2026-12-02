from sqlmodel import SQLModel, create_engine, Session
import time
import logging

logger = logging.getLogger(__name__)

# 数据库配置 - 从环境变量读取
import os
from dotenv import load_dotenv

# 检测是否为开发环境（通过检查是否存在.env文件或特定环境变量）
if os.path.exists('.env'):
    load_dotenv()  # 加载.env文件
    logger.info("✓ 开发环境，已加载.env配置")
else:
    logger.info("✓ 生产环境，从系统环境变量读取配置")

# 从环境变量读取数据库配置（无默认值）
mysql_host = os.getenv("MYSQL_ADDRESS")
mysql_user = os.getenv("MYSQL_USERNAME")
mysql_password = os.getenv("MYSQL_PASSWORD")

if not all([mysql_host, mysql_user, mysql_password]):
    raise EnvironmentError(
        "必须配置 MYSQL_ADDRESS、MYSQL_USERNAME、MYSQL_PASSWORD 环境变量\n"
        "开发环境：创建.env文件并填写配置\n"
        "生产环境：在服务器环境变量或 .env 中配置"
    )

database_url = f"mysql+pymysql://{mysql_user}:{mysql_password}@{mysql_host}/auto_home"

logger.info(f"Database URL: {database_url.split('://')[0]}://***")

# 确保连接使用 utf8mb4 字符集（支持中文）
if '?' not in database_url:
    database_url += '?charset=utf8mb4'
elif 'charset' not in database_url.lower():
    database_url += '&charset=utf8mb4'

logger.info("正在创建数据库引擎...")
engine_start = time.time()
engine = create_engine(
    database_url,
    echo=False,
    pool_size=5,  # 连接池大小
    max_overflow=10,  # 最大溢出连接数
    pool_timeout=30,  # 获取连接超时时间（秒）
    pool_recycle=3600,  # 连接回收时间（秒），避免MySQL断开空闲连接
    pool_pre_ping=True  # 使用前检测连接是否有效
)
logger.info(f"✓ 数据库引擎创建完成，耗时：{time.time() - engine_start:.2f}秒")

def init_db():
    """初始化数据库表结构，检测无表时自动创建"""
    logger.info("正在检查数据库表结构...")

    # 检查是否已有表
    from sqlmodel import SQLModel
    from sqlalchemy import inspect

    inspector = inspect(engine)
    existing_tables = inspector.get_table_names()
    expected_tables = list(SQLModel.metadata.tables.keys())

    if not existing_tables:
        logger.info("📊 检测到空数据库，开始自动创建表结构...")
        logger.info(f"📋 计划创建的表：{', '.join(expected_tables)}")
        table_start = time.time()
        SQLModel.metadata.create_all(engine)
        elapsed = time.time() - table_start
        logger.info(f"✅ 数据库表结构创建完成！耗时：{elapsed:.2f}秒")
        logger.info(f"📝 已创建的表：{', '.join(existing_tables + expected_tables)}")
    else:
        missing_tables = [t for t in expected_tables if t not in existing_tables]
        if missing_tables:
            logger.info(f"⚠️  检测到部分表缺失：{', '.join(missing_tables)}")
            logger.info(f"🔧 开始补建缺失的表...")
            table_start = time.time()
            SQLModel.metadata.create_all(engine)
            elapsed = time.time() - table_start
            logger.info(f"✅ 缺失表补建完成！耗时：{elapsed:.2f}秒")
            logger.info(f"📝 当前所有表：{', '.join(existing_tables + missing_tables)}")
        else:
            logger.info(f"✅ 数据库表结构完整，共发现 {len(existing_tables)} 个表")
            logger.info(f"📝 表列表：{', '.join(existing_tables)}")

    # 无论表结构是否新建，都执行全局配置 seed（幂等），
    # 确保 systemconfig 中的微信凭证/Token 有效期等始终存在，避免启动后配置缺失
    seed_global_configs()


def seed_global_configs():
    """
    从 database/seed_config.sql 读取并执行全局配置的初始化数据（幂等）。
    该脚本仅包含 INSERT ... ON DUPLICATE KEY UPDATE，可安全重复执行。
    路径解析基于本文件位置向上 3 级（backend/app/models -> 仓库根）定位 database/ 目录，
    不依赖当前工作目录，兼容 uvicorn 从不同目录启动与 Vercel 构建环境。
    """
    from pathlib import Path
    from sqlalchemy import text

    seed_path = Path(__file__).resolve().parents[3] / "database" / "seed_config.sql"
    if not seed_path.exists():
        logger.warning(f"⚠ 未找到全局配置 seed 脚本：{seed_path}，跳过 seed（如需默认配置请确保该文件存在）")
        return

    try:
        raw = seed_path.read_text(encoding="utf-8")
        # 按分号拆分语句（脚本仅含注释 + 单条多行 INSERT，拆分后过滤空语句即可）
        statements = [s.strip() for s in raw.split(";") if s.strip() and not s.strip().startswith("--")]
        with engine.begin() as conn:
            for stmt in statements:
                conn.execute(text(stmt))
        logger.info(f"✅ 全局配置 seed 执行完成（{len(statements)} 条语句），路径：{seed_path}")
    except Exception as e:
        # seed 失败不应阻断启动；记录明确告警，便于定位（配置缺失会在首次请求时暴露 500）
        logger.error(f"❌ 全局配置 seed 执行失败：{e}")


def get_session():
    with Session(engine) as session:
        yield session
