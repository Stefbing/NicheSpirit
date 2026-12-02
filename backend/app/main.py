"""Smart Home Controller API - Main Application"""
import os, uvicorn, asyncio, time, logging, hashlib, hmac, json, secrets
from datetime import datetime, timedelta, timezone
from contextlib import asynccontextmanager
from typing import Optional, List, Any

logger = logging.getLogger(__name__)

from fastapi import FastAPI, HTTPException, Depends, Header, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from dotenv import load_dotenv
from sqlmodel import Session, select

from backend.app.services.petkit_service import PetKitService
from backend.app.services.cloudpets_service import cloudpets_service, FeedingPlan as CloudPetsPlan

from backend.app.models.models import User, WeightRecord, SystemConfig, FamilyMember
from backend.app.models.db import get_session, init_db, engine
from backend.app.utils.redis_cache import redis_cache
from backend.app.utils.dashboard_cache_manager import get_dashboard_cache_manager
from backend.app.utils.config_encryptor import ConfigEncryptor
from backend.app.utils.cache_key_builder import (
    build_user_cache_key,
    build_session_cache_key,
    build_platform_first_user_cache_key,
    build_shared_creds_cache_key,
    build_dashboard_cache_key,
    build_petkit_stats_cache_key,
)
from backend.app.scheduler.task_scheduler import scheduler
from backend.app.scheduler.data_sync import sync_petkit_data, sync_cloudpets_data
from backend.app.share_routes import router as share_router

load_dotenv()

# 缓存TTL配置（与 data_sync.py 保持一致）
CACHE_TTL = 600  # 10分钟

# --- AppState & Helpers ---
class AppState:
    def __init__(self):
        self.petkit: Optional[PetKitService] = None
        self.petkit_lock = asyncio.Lock()      # PetKit 全局实例互斥锁
        self.cloudpets = None
        self.cloudpets_lock = asyncio.Lock()    # CloudPets 全局实例互斥锁

state = AppState()

async def _init_service_for_user(platform: str, user_id: int, account: str, password: str) -> bool:
    """Unified service initialization helper (CloudPets/PetKit only) — 加锁防并发覆盖"""
    try:
        logger.info(f"Initializing {platform} service for user {user_id}...")
        if platform == "petkit":
            async with state.petkit_lock:
                state.petkit = PetKitService(account, password, user_id=user_id)
                success = await state.petkit.initialize()
            logger.info(f"{'✓' if success else '⚠'} PetKit init {'success' if success else 'failed'}")
            return success
        elif platform == "cloudpets":
            async with state.cloudpets_lock:
                from backend.app.services import cloudpets_service as cp_module
                state.cloudpets = cp_module.CloudPetsService(user_id=user_id)
                success = await state.cloudpets.initialize(
                    account=account, password=password
                )
            logger.info(f"{'✓' if success else '⚠'} CloudPets init {'success' if success else 'failed'}")
            return success
        else:
            logger.warning(f"Unknown platform: {platform}")
            return False
    except Exception as e:
        logger.error(f"{platform} init failed: {e}")
        return False

async def _get_first_user_with_platform(platform: str) -> Optional[int]:
    """Query first user ID with specified platform config (cached in Redis, 5min TTL)
    【修复】缩短 TTL 从 3600s 到 300s，减少设备分享场景下的缓存延迟
    """
    from backend.app.utils.redis_cache import redis_cache
    cache_key = build_platform_first_user_cache_key(platform)

    cached = await redis_cache.get(cache_key)
    if cached is not None:
        return cached

    try:
        from sqlmodel import Session, select
        from backend.app.models.models import SystemConfig
        from backend.app.models.db import engine
        loop = asyncio.get_running_loop()
        def _query():
            with Session(engine) as session:
                stmt = select(SystemConfig.user_id).where(
                    SystemConfig.platform == platform, SystemConfig.key == "account"
                ).distinct()
                ids = session.exec(stmt).all()
                return ids[0] if ids else None
        result = await loop.run_in_executor(None, _query)
        await redis_cache.set(cache_key, result, ttl=300)
        return result
    except Exception as e:
        logger.warning(f"Query {platform} user failed: {e}")
        return None

@asynccontextmanager
async def lifespan(app: FastAPI):
    """Manage app startup and shutdown"""
    start_time = time.time()
    logger.info("=== Starting application ===")

    init_db()
    logger.info(f"✓ DB initialized in {time.time() - start_time:.2f}s")

    # 加载全局运行时配置到缓存（systemconfig → 内存，DB 缺失则回退环境变量）
    await _load_global_configs()

    # 加载设备缓存（启动时全量加载，后续按需刷新）
    from backend.app.utils.device_cache import device_cache
    await device_cache.load_all()

    # 并行初始化所有服务（减少总启动时间）
    logger.info("Initializing services...")
    svc_start = time.time()

    # 并行获取配置
    from backend.app.utils.config_manager import get_configs_batch
    config_queries = [
        ("account", None, "cloudpets"),
        ("password", None, "cloudpets"),
        ("account", None, "petkit"),
        ("password", None, "petkit"),
    ]
    configs = await get_configs_batch(config_queries)

    # CloudPets 初始化
    cp_account = configs.get("account_0_cloudpets")
    cp_password = configs.get("password_0_cloudpets")
    if cp_account and cp_password:
        first_user_id = await _get_first_user_with_platform("cloudpets")
        if first_user_id:
            success = await _init_service_for_user("cloudpets", first_user_id, cp_account, cp_password)
            if not success:
                state.cloudpets = None
        else:
            await cloudpets_service.initialize()
            state.cloudpets = cloudpets_service
    else:
        await cloudpets_service.initialize()
        state.cloudpets = cloudpets_service

    # PetKit 初始化
    pk_account = configs.get("account_0_petkit")
    pk_password = configs.get("password_0_petkit")
    if pk_account and pk_password:
        petkit_user_id = await _get_first_user_with_platform("petkit")
        if petkit_user_id:
            state.petkit = PetKitService(pk_account, pk_password, user_id=petkit_user_id)
            try:
                await state.petkit.initialize()
            except Exception as e:
                logger.error(f"PetKit connection failed: {e}")
                state.petkit = None
        else:
            state.petkit = PetKitService(pk_account, pk_password)
            try:
                await state.petkit.initialize()
            except Exception as e:
                logger.error(f"PetKit connection failed: {e}")
                state.petkit = None

    logger.info(f"✓ Services initialized in {time.time() - svc_start:.2f}s")

    # 启动时清理脏数据：user_id!=0 且 key 不在允许集合中的记录
    try:
        from backend.app.models.models import SystemConfig
        from sqlmodel import Session, select
        from backend.app.models.db import engine

        VALID_USER_KEYS = {'account', 'password', 'token', 'ble_address'}
        def _cleanup():
            with Session(engine) as session:
                dirty = session.exec(
                    select(SystemConfig).where(
                        SystemConfig.user_id != 0,
                        SystemConfig.is_active == True,
                        SystemConfig.key.notin_(VALID_USER_KEYS),
                    )
                ).all()
                for rec in dirty:
                    rec.is_active = False
                    session.add(rec)
                if dirty:
                    session.commit()
                    logger.info(f"🧹 清理了 {len(dirty)} 条脏数据记录 (user_id!=0, key不在允许集合)")
                else:
                    logger.debug("无脏数据需要清理")
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(None, _cleanup)
    except Exception as e:
        logger.warning(f"启动时清理脏数据失败（非致命）: {e}")

    # 后台定期清理过期分享（每5分钟执行一次）
    async def cleanup_expired_shares():
        """自动撤销所有已过期的分享"""
        try:
            from backend.app.models.models import DeviceShare
            from backend.app.models.db import engine
            from sqlmodel import Session, select
            loop = asyncio.get_running_loop()
            def _cleanup():
                with Session(engine) as s:
                    now_ms = int(time.time() * 1000)
                    expired = s.exec(
                        select(DeviceShare).where(
                            DeviceShare.status.in_(["accepted", "pending"]),
                            DeviceShare.expires_at <= now_ms,
                        )
                    ).all()
                    if not expired:
                        return 0, []
                    to_users = set()
                    for share in expired:
                        share.status = "revoked"
                        s.add(share)
                        if share.to_user_id:
                            to_users.add(share.to_user_id)
                    s.commit()
                    return len(expired), list(to_users)
            count, to_users = await loop.run_in_executor(None, _cleanup)
            if count:
                logger.info(f"⏰ 后台清理了 {count} 个过期分享")
                from backend.app.utils.device_cache import device_cache
                for uid in to_users:
                    await device_cache.invalidate_user(uid)
        except Exception as e:
            logger.error(f"Expired share cleanup failed: {e}")

    await scheduler.add_task('expired_share_cleanup', cleanup_expired_shares, interval=300, immediate=True)
    await scheduler.start()

    # ── 初始化 Redis 缓存（读写分离架构） ──
    await redis_cache.connect()

    # ── 注册后台数据同步任务（每 5 分钟同步第三方 API → Redis） ──
    await scheduler.add_task('sync_petkit', sync_petkit_data, interval=300, immediate=True)
    await scheduler.add_task('sync_cloudpets', sync_cloudpets_data, interval=300, immediate=True)
    logger.info("✓ 数据同步任务已注册（PetKit + CloudPets, 每 5 分钟）")

    logger.info(f"=== App initialized in {time.time() - start_time:.2f}s ===")

    yield

    # Shutdown
    logger.info("Shutting down...")
    await scheduler.stop()
    if state.petkit:
        await state.petkit.close()
    if state.cloudpets:
        await state.cloudpets.close()
    await redis_cache.close()

# --- App Config ---
app = FastAPI(title="Smart Home Controller", version="0.3.0", lifespan=lifespan)
app.include_router(share_router)

app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_credentials=True, allow_methods=["*"], allow_headers=["*"])

async def _get_user_credentials(user_id: int, platform: str):
    """获取用户指定平台的账号密码，返回 (account, password) 或 (None, None)
    【修复】自有凭据不足时回退到 SharedDeviceConfig 共享凭据"""
    from backend.app.utils.config_manager import get_configs_batch
    configs = await get_configs_batch([
        ("account", user_id, platform),
        ("password", user_id, platform),
    ])
    account = configs.get(f"account_{user_id}_{platform}")
    password = configs.get(f"password_{user_id}_{platform}")

    if account and password:
        return account, password

    # 【修复】共享凭据回退
    shared_creds = await _get_shared_platform_credentials(user_id)
    if platform in shared_creds:
        acct = shared_creds[platform].get("account", "")
        pwd = shared_creds[platform].get("password", "")
        logger.info(f"[Credentials] 用户 {user_id} 使用共享的 {platform} 凭据: acct={acct[:4]}***")
        return acct, pwd

    logger.warning(f"[Credentials] 用户 {user_id} 的 {platform} 凭据全部不可用（自有空+共享无）")
    return account, password


async def _get_petkit_for_user(user_id: int):
    """获取 PetKit 服务实例（优先复用全局，否则创建临时）
    返回 (service, is_temp) 元组，调用方需在 is_temp=True 时手动 close
    """
    if state.petkit and getattr(state.petkit, 'user_id', None) == user_id:
        return state.petkit, False
    account, password = await _get_user_credentials(user_id, "petkit")
    if not account or not password:
        return None, False
    temp = PetKitService(account, password, user_id=user_id)
    await temp.initialize()
    return temp, True


async def _get_cloudpets_for_user(user_id: int):
    """获取 CloudPets 服务实例（优先复用全局，否则创建临时）
    【修复】获取凭据时回退到共享凭据
    【修复】全局实例 user_id=None 时自动适配实际用户，避免每次都创建临时实例
    返回 (service, is_temp) 元组
    """
    # 尝试复用全局实例（user_id 匹配时）
    if state.cloudpets and getattr(state.cloudpets, 'user_id', None) == user_id:
        return state.cloudpets, False

    account, password = await _get_user_credentials(user_id, "cloudpets")
    if not account or not password:
        logger.warning(f'[CP_Svc] user={user_id} 凭据为空，无法初始化服务')
        return None, False

    from backend.app.services import cloudpets_service as cp_module

    # 如果全局实例存在但没有 user_id，重新初始化并复用
    if state.cloudpets and state.cloudpets.user_id is None:
        async with state.cloudpets_lock:
            if state.cloudpets and state.cloudpets.user_id is None:
                state.cloudpets.user_id = user_id
                state.cloudpets.account = account
                state.cloudpets.password = password
                state.cloudpets.client.headers.pop("authorization", None)
                # 以新 user_id 重新加载/登录
                await state.cloudpets.initialize(account=account, password=password)
                logger.info(f'[CP_Svc] 全局实例已适配 user={user_id}')
                return state.cloudpets, False

    logger.info(f'[CP_Svc] user={user_id} 使用凭据初始化临时服务: acct={account[:4] if account else "?"}***')
    temp = cp_module.CloudPetsService(user_id=user_id)
    await temp.initialize(account=account, password=password)
    return temp, True


async def _release_service(service, is_temp):
    """安全释放临时服务"""
    if is_temp and service and hasattr(service, 'close'):
        try:
            await service.close()
        except Exception:
            pass


async def _warm_owner_cache_if_shared(actor_user_id: int, platform: str, actor_cache_key: str, data: Any):
    """
    【修复】共享用户获取到最新数据后，同步预热所有者的权威缓存
    确保 Dashboard（读所有者键）立即可见最新数据，无需等待所有者自行触发 API 调用。

    场景：B（共享用户）调用了设备 API 获取到数据，缓存到 user_B_xxx。
         Dashboard 读的是 user_A_xxx（所有者键），发现 MISS 则返回空。
         此函数将 B 的最新数据复制到 user_A_xxx，使 Dashboard 命中。

    参数:
        actor_user_id: 操作者 user_id（当前请求用户）
        platform: 平台名（"petkit" / "cloudpets"）
        actor_cache_key: 操作者的缓存键（如 "user_B_petkit_devices"）
        data: 要缓存的数据
    """
    try:
        from backend.app.utils.redis_cache import redis_cache
        # 先判断操作者是否是共享用户
        shared_creds_key = f"shared_creds:user_{actor_user_id}"
        creds = await redis_cache.get(shared_creds_key)
        if not creds or platform not in creds:
            return  # 不是共享用户，无需处理

        owner_id = await _get_first_user_with_platform(platform)
        if not owner_id or owner_id == actor_user_id:
            return  # 自己就是所有者，无需处理

        owner_key = actor_cache_key.replace(f"user_{actor_user_id}", f"user_{owner_id}")
        if owner_key != actor_cache_key:
            await redis_cache.set(owner_key, data, ttl=300)
            logger.debug(
                f"[CacheWarm] 共享用户 {actor_user_id} 预热所有者 {owner_id} 缓存: "
                f"{actor_cache_key} → {owner_key}"
            )
    except Exception as e:
        logger.warning(f"[CacheWarm] 预热失败（非致命）: {e}")


async def _update_petkit_cache_after_operation(owner_user_id: int, actor_user_id: int, device_id: str, action: str):
    """
    【写入式缓存】设备操作成功后，在缓存中更新受影响设备的字段，替代清空所有缓存。

    策略：
    1. 读取 owner 的权威缓存 `user_{owner}_petkit_devices`
    2. 找到 device_id 对应的设备，更新其 state_summary 中的操作相关字段
    3. 写回 owner 缓存
    4. 同时更新操作者（actor）的缓存（如果是共享用户）

    这样所有用户在 Dashboard 上看到的设备不再是"空"的，
    而是能立即看到操作后的状态（如工作状态变为 cleaning）。
    """
    try:
        from backend.app.utils.redis_cache import redis_cache
        owner_key = build_user_cache_key(owner_user_id, "petkit_devices")
        cached = await redis_cache.get(owner_key)
        if not cached or not isinstance(cached, list):
            logger.debug(f"[WriteCache] 无缓存可更新（skip）: owner={owner_user_id}")
            return

        updated = False
        for dev in cached:
            if not isinstance(dev, dict):
                continue
            if str(dev.get('id', '')) == str(device_id):
                # 更新受影响的状态字段
                if 'state_summary' not in dev or not isinstance(dev['state_summary'], dict):
                    dev['state_summary'] = {}
                dev['state_summary']['last_action'] = action
                dev['state_summary']['work_state'] = action
                dev['updated_at'] = int(time.time() * 1000)
                updated = True
                logger.info(
                    f"[WriteCache] 更新设备 {device_id} 缓存状态: "
                    f"action={action}, owner={owner_user_id}"
                )
                break

        if not updated:
            logger.debug(f"[WriteCache] 未找到设备 {device_id} 或无需更新")
            return

        # 写回 owner 缓存（保持原 TTL 不变，使用 set 不带 ttl 不会刷新 TTL
        # 所以用 get 现 TTL 再 set... 简化起见，用默认 TTL 300s）
        await redis_cache.set(owner_key, cached, ttl=300)

        # 如果是共享用户操作，也更新 actor 的缓存
        if actor_user_id != owner_user_id:
            actor_key = build_user_cache_key(actor_user_id, "petkit_devices")
            await redis_cache.set(actor_key, cached, ttl=300)
            logger.debug(f"[WriteCache] 同步更新 actor {actor_user_id} 缓存")

        # 失效共享凭据缓存（确保共享用户下次读取时看到最新 state）
        from backend.app.utils.redis_cache import redis_cache as _rc
        await _invalidate_shared_caches(owner_user_id, "petkit")

    except Exception as e:
        logger.warning(f"[WriteCache] 缓存更新失败（保留原数据）: {e}")


async def _update_cloudpets_servings_cache_after_feed(actor_user_id: int, amount: int):
    """
    【写入式缓存】CloudPets 投喂成功后，递增缓存中的今日投喂次数。

    不删除缓存，原地更新 servings 计数，使 Dashboard 立即反映新的投喂次数。
    """
    try:
        from backend.app.utils.redis_cache import redis_cache
        cache_key = build_user_cache_key(actor_user_id, "cloudpets_servings")
        cached = await redis_cache.get(cache_key)
        if cached is not None:
            if isinstance(cached, dict):
                current = int(cached.get("result", 0))
                cached["result"] = current + amount
                await redis_cache.set(cache_key, cached, ttl=120)
                logger.info(f"[WriteCache] 投喂缓存递增: {current} → {cached['result']}")

        # 如果是共享用户，也更新所有者的缓存
        shared_creds_key = f"shared_creds:user_{actor_user_id}"
        creds = await redis_cache.get(shared_creds_key)
        if creds and "cloudpets" in creds:
            owner_id = await _get_first_user_with_platform("cloudpets")
            if owner_id and owner_id != actor_user_id:
                owner_key = build_user_cache_key(owner_id, "cloudpets_servings")
                owner_cached = await redis_cache.get(owner_key)
                if owner_cached is not None:
                    if isinstance(owner_cached, dict):
                        current = int(owner_cached.get("result", 0))
                        owner_cached["result"] = current + amount
                        await redis_cache.set(owner_key, owner_cached, ttl=120)
                        logger.info(f"[WriteCache] 所有者投喂缓存递增: {current} → {owner_cached['result']}")

    except Exception as e:
        logger.warning(f"[WriteCache] CloudPets 投喂缓存更新失败（保留原数据）: {e}")


# 静态页面路由已全部移除（前端使用微信小程序原生页面）
# --- Dashboard API ---
async def _get_shared_platform_credentials(user_id: int) -> dict:
    """
    【新增】查询该用户接受的共享设备分享者的原始凭据
    返回: { "petkit": {"account": "real_account", "password": "real_password"}, ... }
    如果用户没有接受的分享，返回空字典
    """
    try:
        from backend.app.models.models import DeviceShare, SharedDeviceConfig, SystemConfig

        def _query():
            with Session(engine) as session:
                # 查该用户已接受的分享记录
                shares = session.exec(
                    select(DeviceShare).where(
                        DeviceShare.to_user_id == user_id,
                        DeviceShare.status == "accepted"
                    )
                ).all()

                if not shares:
                    return {}

                # 收集所有分享者的 platform
                platform_set = set()
                for share in shares:
                    device_keys = json.loads(share.device_keys) if share.device_keys else []
                    for dk in device_keys:
                        parts = dk.split('_', 1)
                        if parts:
                            platform_set.add(parts[0])

                if not platform_set:
                    return {}

                # 获取分享者们的原始凭据（从多个分享者中汇总）
                result = {}
                for platform in platform_set:
                    # 找最近接受的分享中该平台的凭据
                    shared_configs = session.exec(
                        select(SharedDeviceConfig).where(
                            SharedDeviceConfig.to_user_id == user_id,
                            SharedDeviceConfig.platform == platform
                        ).order_by(SharedDeviceConfig.id.desc())
                    ).all()

                    if not shared_configs:
                        continue

                    # 取最新的分享记录，然后读取分享者的原始凭据
                    latest_shared = shared_configs[0]
                    # 找到对应的分享记录获取 from_user_id
                    share_record = session.get(DeviceShare, latest_shared.share_id)
                    if not share_record:
                        continue

                    # 【时效检查】如果分享已过期，跳过并不再返回凭据
                    now_ms = int(time.time() * 1000)
                    if share_record.status != "accepted" or now_ms > share_record.expires_at:
                        # 自动标记为已过期
                        if share_record.status == "accepted":
                            share_record.status = "revoked"
                            session.add(share_record)
                            session.commit()
                        continue

                    # 读取分享者的原始凭据（解密）
                    from_user_id = share_record.from_user_id
                    config_rows = session.exec(
                        select(SystemConfig).where(
                            SystemConfig.user_id == from_user_id,
                            SystemConfig.key.in_(["account", "password"]),
                            SystemConfig.platform == platform,
                            SystemConfig.is_active == True
                        )
                    ).all()

                    account_val = None
                    password_val = None
                    for cfg in config_rows:
                        val = ConfigEncryptor.decrypt(cfg.value) if cfg.is_encrypted else cfg.value
                        if cfg.key == "account":
                            account_val = val
                        elif cfg.key == "password":
                            password_val = val

                    if account_val and password_val:
                        result[platform] = {"account": account_val, "password": password_val}
                    # BLE 平台（xiaomi）无需凭据，标记即可
                    elif platform in ('xiaomi',):
                        result[platform] = {"account": '', "password": '', '_is_ble': True}

                # 【诊断】打印共享凭据查找结果
                import logging as _log
                _log.getLogger(__name__).info(
                    f'[SharedCreds] user={user_id} found_shares={len(shares)}, '
                    f'platforms={list(platform_set)}, result={list(result.keys())}'
                )
                return result

        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, _query)
    except Exception as e:
        logger.error(f"Failed to get shared platform credentials for user {user_id}: {e}")
        return {}


# 【修复】用户级平台数据源查询函数（替代全局 _get_first_user_with_platform）
# 优先使用当前用户自有凭据，其次共享凭据，最后回退到第一个配置用户
async def _get_pk_user_for_dashboard(request_user_id: int, user_platforms: dict, shared_creds: dict) -> Optional[int]:
    """获取当前用户的 PetKit 数据源 user_id"""
    # 1. 当前用户自有
    pk_rec = user_platforms.get('petkit')
    if pk_rec and pk_rec.is_complete and not pk_rec.is_shared:
        return request_user_id
    # 2. 共享凭据
    if 'petkit' in shared_creds:
        # 共享凭据来自分享者，读取分享者的缓存
        return await _get_first_user_with_platform("petkit")
    # 3. 回退
    return await _get_first_user_with_platform("petkit")


async def _get_cp_user_for_dashboard(request_user_id: int, user_platforms: dict, shared_creds: dict) -> Optional[int]:
    """获取当前用户的 CloudPets 数据源 user_id"""
    cp_rec = user_platforms.get('cloudpets')
    if cp_rec and cp_rec.is_complete and not cp_rec.is_shared:
        return request_user_id
    if 'cloudpets' in shared_creds:
        return await _get_first_user_with_platform("cloudpets")
    return await _get_first_user_with_platform("cloudpets")

# ============================================================================
# WeChat 小程序登录认证（OpenID 绑定 + 静默免密直登）
# ============================================================================

# --- 运行时动态配置（存储在 Redis 中，启动时从 systemconfig 加载）---
_GLOBAL_CONFIG_KEYS = ["WECHAT_APPID", "WECHAT_SECRET", "TOKEN_EXPIRE_HOURS"]
_GLOBAL_CONFIG_REDIS_KEY = "global_configs"

# 【Token 自动续期阈值】当 token 距离过期不足该值时，自动延长到完整生命周期
# 默认 24 小时 - 即"距离过期还剩不到 24 小时就续期"，保证活跃用户几乎不会遇到 401
_TOKEN_REFRESH_THRESHOLD_MS = 24 * 3600 * 1000

# 【性能优化】token 过期毫秒数本地缓存（5分钟），避免 get_current_user 对每个请求都访问 Redis
_token_expire_ms_cache: Optional[int] = None
_token_expire_ms_cache_time: int = 0
_TOKEN_EXPIRE_CACHE_TTL_MS = 5 * 60 * 1000

async def _get_token_expire_ms() -> int:
    """从 Redis 获取 token 过期毫秒数（带 5 分钟本地缓存），回退默认 720 小时"""
    global _token_expire_ms_cache, _token_expire_ms_cache_time
    now = int(time.time() * 1000)
    if _token_expire_ms_cache is not None and (now - _token_expire_ms_cache_time) < _TOKEN_EXPIRE_CACHE_TTL_MS:
        return _token_expire_ms_cache

    from backend.app.utils.redis_cache import redis_cache
    data = await redis_cache.get(_GLOBAL_CONFIG_REDIS_KEY) or {}
    hours_str = data.get("TOKEN_EXPIRE_HOURS") or "720"
    result_ms = int(hours_str) * 3600 * 1000
    _token_expire_ms_cache = result_ms
    _token_expire_ms_cache_time = now
    return result_ms


async def generate_session_token() -> tuple[str, str, int]:
    """
    生成会话 token
    返回: (raw_token, token_hash, expires_at)
    - raw_token: 返回给前端（32字节hex，共64字符）
    - token_hash: SHA256(raw_token)，存入user表
    - expires_at: 毫秒时间戳
    """
    raw_token = secrets.token_hex(32)
    token_hash = hashlib.sha256(raw_token.encode()).hexdigest()
    expires_at = int(time.time() * 1000) + await _get_token_expire_ms()
    return raw_token, token_hash, expires_at


def hash_token(token: str) -> str:
    """对token做SHA256哈希（用于查询匹配）"""
    return hashlib.sha256(token.encode()).hexdigest()


async def get_current_user(
    authorization: Optional[str] = Header(None),
    session: Session = Depends(get_session),
) -> User:
    """
    从 Authorization Header 解析当前用户（替换JWT中间件）
    用法: current_user: User = Depends(get_current_user)
    通过 FastAPI DI 统一管理 session，消除 detached 对象隐患。

    【Token 自动续期】当 token 距离过期不足阈值时，
    自动延长 token_expires_at 到完整生命周期，用户无感知。
    """
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="未登录")
    token = authorization.removeprefix("Bearer ").strip()
    if not token:
        raise HTTPException(status_code=401, detail="Token为空")
    token_hash = hash_token(token)
    now = int(time.time() * 1000)

    # 使用 DI 注入的 session，与路由处理器共享同一个 session
    user = session.exec(
        select(User).where(User.token_hash == token_hash)
    ).first()

    if not user:
        raise HTTPException(status_code=401, detail={
            "code": "TOKEN_INVALID",
            "message": "Token无效或已过期",
        })

    if user.token_expires_at is None or user.token_expires_at <= now:
        raise HTTPException(status_code=401, detail={
            "code": "TOKEN_EXPIRED",
            "message": "Token已过期，请重新登录",
        })

    # 【Token 自动续期 - Sliding Window】
    try:
        token_lifetime_ms = await _get_token_expire_ms()
        refresh_threshold_ms = min(
            _TOKEN_REFRESH_THRESHOLD_MS,
            token_lifetime_ms // 4,
        )
        if user.token_expires_at - now < refresh_threshold_ms:
            user.token_expires_at = now + token_lifetime_ms
            user.updated_at = now
            session.add(user)
            session.commit()
            logger.debug(
                f"[Auth] Token 自动续期: user_id={user.id}, "
                f"new_expiry_in={token_lifetime_ms // 3600000}h"
            )
    except Exception as e:
        logger.warning(f"[Auth] Token 自动续期失败（非致命）: {e}")

    return user


def hash_password(password: str) -> str:
    """使用 bcrypt 哈希密码"""
    import bcrypt
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(plain_password: str, hashed: str) -> bool:
    """验证密码"""
    import bcrypt
    return bcrypt.checkpw(plain_password.encode("utf-8"), hashed.encode("utf-8"))


# --- 系统配置全局缓存 ---
# 两级缓存：进程内内存（5min TTL，Redis 不可用时的兜底） + Redis（24h TTL，跨进程共享）
_GLOBAL_CONFIG_CACHE: dict = {}
_GLOBAL_CONFIG_CACHE_TIME: int = 0
_GLOBAL_CONFIG_CACHE_TTL_MS = 5 * 60 * 1000


async def _load_global_configs():
    """
    从 systemconfig 加载所有全局配置：
    - 始终先读 DB（user_id=0），DB 缺失则回退环境变量
    - 写入 Redis（24h TTL，不可用时静默跳过）
    - 同时写入进程内内存缓存（Redis 宕机时的兜底，保证配置类接口不因此 500）
    """
    from backend.app.utils.config_manager import get_config_from_db
    from backend.app.utils.redis_cache import redis_cache

    global _GLOBAL_CONFIG_CACHE, _GLOBAL_CONFIG_CACHE_TIME

    loaded = {}
    for key in _GLOBAL_CONFIG_KEYS:
        db_val = await get_config_from_db(key, user_id=0)
        if db_val:
            loaded[key] = db_val.strip()
        else:
            if key == "TOKEN_EXPIRE_HOURS":
                loaded[key] = "720"
            else:
                env_val = os.getenv(key, "")
                if env_val:
                    loaded[key] = env_val.strip()

    # Redis 缓存（不可用时静默跳过，不影响启动）
    await redis_cache.set(_GLOBAL_CONFIG_REDIS_KEY, loaded, ttl=86400)
    # 进程内兜底缓存（Redis 宕机时仍可读到正确配置）
    _GLOBAL_CONFIG_CACHE = loaded
    _GLOBAL_CONFIG_CACHE_TIME = int(time.time() * 1000)

    missing = [k for k in _GLOBAL_CONFIG_KEYS if k not in loaded]
    if missing:
        logger.warning(f"⚠ systemconfig+env 均缺失以下配置: {missing}")
    else:
        logger.info(f"✓ 全局配置已加载: {list(loaded.keys())}")


async def _ensure_global_config(key: str) -> str:
    """
    按需获取单个全局配置值。
    读取优先级：进程内缓存 → Redis → 重新加载(DB+env)。
    Redis 不可用时仍可从 DB 直读并写入进程内缓存，避免误报 500。
    仅当 DB 与 env 均无该配置时才抛 500。
    """
    from backend.app.utils.redis_cache import redis_cache

    global _GLOBAL_CONFIG_CACHE, _GLOBAL_CONFIG_CACHE_TIME
    now = int(time.time() * 1000)

    # 1) 进程内内存缓存（5min，兜底 Redis 宕机）
    if _GLOBAL_CONFIG_CACHE and (now - _GLOBAL_CONFIG_CACHE_TIME) < _GLOBAL_CONFIG_CACHE_TTL_MS:
        val = _GLOBAL_CONFIG_CACHE.get(key)
        if val:
            return val

    # 2) Redis 缓存
    data = await redis_cache.get(_GLOBAL_CONFIG_REDIS_KEY) or {}
    val = data.get(key)
    if val:
        return val

    # 3) 缓存未命中 → 重新加载（读 DB + env，并填充进程内缓存）
    await _load_global_configs()
    val = _GLOBAL_CONFIG_CACHE.get(key)
    if val:
        return val
    data = await redis_cache.get(_GLOBAL_CONFIG_REDIS_KEY) or {}
    val = data.get(key)
    if not val:
        raise HTTPException(
            status_code=500,
            detail=f"系统配置 {key} 缺失，请检查 systemconfig 表或环境变量",
        )
    return val


async def wx_code2session(code: str) -> dict:
    """通过微信 code 换取 openid 和 session_key（配置来自 systemconfig 全局缓存）"""
    appid = await _ensure_global_config("WECHAT_APPID")
    secret = await _ensure_global_config("WECHAT_SECRET")

    import httpx
    import ssl

    url = "https://api.weixin.qq.com/sns/jscode2session"
    params = {
        "appid": appid,
        "secret": secret,
        "js_code": code,
        "grant_type": "authorization_code",
    }

    # 部分环境可能缺失系统 CA 证书，先尝试默认验证，失败则降级；
    # 同时兜底所有网络层异常（超时/协议错误/JSON 解析失败），统一转化为 502，避免泄漏 500
    for attempt, verify in enumerate([True, False]):
        try:
            client_kwargs = {"timeout": 10.0}
            if not verify:
                client_kwargs["verify"] = False
                logger.warning("微信 API SSL 验证已禁用（降级模式）")
            async with httpx.AsyncClient(**client_kwargs) as client:
                resp = await client.get(url, params=params)
                data = resp.json()
            break
        except (httpx.HTTPError, ssl.SSLError, ValueError) as e:
            # httpx.HTTPError 覆盖 ConnectError/ConnectTimeout/ReadTimeout/RemoteProtocolError 等；
            # ValueError 覆盖 resp.json() 解析失败（非 JSON 响应）
            if attempt == 0:
                logger.warning(f"微信 API 请求失败，尝试禁用 SSL 验证重试: {e}")
                continue
            logger.error(f"微信 API 请求失败（已尝试降级）: {e}")
            raise HTTPException(
                status_code=502,
                detail="微信服务请求失败（请确认本地网络可访问 api.weixin.qq.com）",
            )
    else:
        # 两次尝试均抛异常（理论上不会到达，上面的 except 已 raise）
        raise HTTPException(status_code=502, detail="微信服务请求失败")

    if "errcode" in data and data["errcode"] != 0:
        logger.error(f"微信 code2session 失败: {data}")
        raise HTTPException(status_code=400, detail=f"微信登录失败: {data.get('errmsg', '未知错误')}")

    return {
        "openid": data.get("openid", ""),
        "session_key": data.get("session_key", ""),
        "unionid": data.get("unionid"),
    }


async def _invalidate_shared_caches(owner_user_id: int, platform: str):
    """【共享同步】当 owner_user_id 的设备数据变更时，失效所有被分享者的缓存
    使所有通过分享访问该设备的用户（B/C/D...）刷新数据
    """
    try:
        from backend.app.models.models import DeviceShare
        from sqlmodel import select
        loop = asyncio.get_running_loop()
        def _query_recipients():
            with Session(engine) as s:
                shares = s.exec(
                    select(DeviceShare).where(
                        DeviceShare.from_user_id == owner_user_id,
                        DeviceShare.status == "accepted"
                    )
                ).all()
                return [sh.to_user_id for sh in shares if sh.to_user_id]
        recipients = await loop.run_in_executor(None, _query_recipients)
        if not recipients:
            return

        cache_keys = set()
        for uid in recipients:
            if platform == "petkit":
                cache_keys.add(build_shared_creds_cache_key(uid))
                cache_keys.add(build_user_cache_key(uid, "petkit_devices"))
                cache_keys.add(build_user_cache_key(uid, "petkit_devices_with_stats"))
            elif platform == "cloudpets":
                cache_keys.add(build_shared_creds_cache_key(uid))
                cache_keys.add(build_user_cache_key(uid, "cloudpets_servings"))
                cache_keys.add(build_user_cache_key(uid, "cloudpets_plans"))
        for key in cache_keys:
            await redis_cache.delete(key)
        if recipients:
            logger.info(f"[ShareSync] 已失效 {platform} 缓存: owner={owner_user_id}, recipients={recipients}")
    except Exception as e:
        logger.warning(f"[ShareSync] 失效共享缓存失败（非致命）: {e}")


async def _sync_all_shared_caches(platform: str, actor_user_id: int):
    """【统一缓存同步】写操作后的完整缓存同步机制

    核心设计：
    - 以设备原始所有者（from_user_id）的缓存为"权威数据源"
    - 任何用户（A或B）执行写操作后，必须：
      1. 清除权威缓存（owner的），强制下次从第三方API重新获取最新数据
      2. 清除当前操作者（actor）的缓存
      3. 失效所有其他被分享者的缓存
    - 读操作时通过 _get_shared_cache() 回退到权威缓存

    这样保证：A和B始终看到同一份最新的设备数据
    """
    try:
        # 1. 查找该平台的设备所有者（权威数据源）
        owner_id = await _get_first_user_with_platform(platform)
        if not owner_id:
            logger.warning(f"[CacheSync] 无法找到 {platform} 平台的设备所有者")
            return

        # 2. 收集需要清除的所有缓存key
        keys_to_delete = []

        # 权威缓存（owner的）
        if platform == "petkit":
            keys_to_delete.extend([
                build_user_cache_key(owner_id, "petkit_devices"),
                build_user_cache_key(owner_id, "petkit_devices_with_stats"),
            ])
        elif platform == "cloudpets":
            keys_to_delete.extend([
                build_user_cache_key(owner_id, "cloudpets_servings"),
                build_user_cache_key(owner_id, "cloudpets_plans"),
            ])

        # 当前操作者的缓存（如果操作者不是owner）
        if actor_user_id != owner_id:
            if platform == "petkit":
                keys_to_delete.extend([
                    build_user_cache_key(actor_user_id, "petkit_devices"),
                    build_user_cache_key(actor_user_id, "petkit_devices_with_stats"),
                ])
            elif platform == "cloudpets":
                keys_to_delete.extend([
                    build_user_cache_key(actor_user_id, "cloudpets_servings"),
                    build_user_cache_key(actor_user_id, "cloudpets_plans"),
                ])

        # 3. 执行批量删除
        for key in keys_to_delete:
            await redis_cache.delete(key)

        # 4. 失效所有被分享者的缓存（包括 actor_user_id 如果他是被分享者）
        await _invalidate_shared_caches(owner_id, platform)

        # 5. 同步清除 device_cache
        from backend.app.utils.device_cache import device_cache
        await device_cache.invalidate_user(owner_id)
        if actor_user_id != owner_id:
            await device_cache.invalidate_user(actor_user_id)

        logger.info(f"[CacheSync] {platform} 缓存已完全同步: actor={actor_user_id}, owner={owner_id}")

    except Exception as e:
        logger.error(f"[CacheSync] 统一缓存同步失败: {e}")


@app.get("/api/dashboard/data")
async def get_dashboard_data(
    force_refresh: bool = False,
    current_user: User = Depends(get_current_user),
    session: Session = Depends(get_session)
):
    """
    获取Dashboard数据 - 优化后的缓存策略

    【优化点】
    1. 使用DashboardCacheManager统一管理缓存
    2. 缓存TTL从60秒提升到300秒（与数据同步间隔对齐）
    3. 添加缓存命中率监控
    4. 支持智能缓存预热

    - force_refresh=True: 强制刷新缓存
    - force_refresh=False: 优先读缓存，缓存miss则查询
    """
    try:
        user_id = current_user.id

        # 【优化】使用DashboardCacheManager
        cache_manager = get_dashboard_cache_manager(redis_cache)

        # 1. 如果不强制刷新，先读缓存（L1）
        if not force_refresh:
            cached = await cache_manager.get_dashboard_cache(user_id)
            if cached is not None:
                # 缓存命中，补充实时数据（如有必要）
                logger.info(f"[Dashboard] L1缓存命中 user_id={user_id}")
                return cached
            else:
                logger.info(f"[Dashboard] L1缓存未命中 user_id={user_id}")

        # 2. 缓存miss或强制刷新，查询数据
        logger.info(f"[Dashboard] 查询数据 user_id={user_id} force_refresh={force_refresh}")

        dashboard_data = {}

        # ── 1. 设备平台列表（DeviceCache → Redis） ──
        from backend.app.utils.device_cache import device_cache
        user_platforms = await device_cache.get_user_platforms(user_id)
        logger.info(f"[CacheLog] user={user_id} device_cache platforms={list(user_platforms.keys())}")

        dashboard_data['device_platforms'] = [
            {
                'platform': p, 'device_name': r.device_name,
                'device_key': r.device_key, 'is_ble': r.is_ble,
                'is_complete': r.is_complete, 'is_shared': False,
            }
            for p, r in user_platforms.items()
        ]

        # ── 2. 共享凭据（Redis 缓存 600s，共享变化不频繁） ──
        shared_cache_key = build_shared_creds_cache_key(user_id)
        shared_creds = await cache_manager.get_component_cache(user_id, 'shared_creds')
        if shared_creds is None:
            shared_creds = await _get_shared_platform_credentials(user_id)
            # 缓存共享凭据
            await cache_manager.set_component_cache(user_id, 'shared_creds', shared_creds)
            logger.info(f"[CacheLog] user={user_id} shared_creds MISS → DB查询完成 keys={list(shared_creds.keys()) if shared_creds else '空'}")
        else:
            logger.info(f"[CacheLog] user={user_id} shared_creds HIT keys={list(shared_creds.keys()) if shared_creds else '空'}")

        existing_complete = {p['platform'] for p in dashboard_data['device_platforms'] if p['is_complete']}
        for platform_name, cred_info in shared_creds.items():
            if platform_name not in existing_complete:
                is_ble = cred_info.get('_is_ble', False)
                dashboard_data['device_platforms'].append({
                    'platform': platform_name, 'device_name': f'shared_{platform_name}',
                    'device_key': f'{platform_name}_shared', 'is_ble': is_ble,
                    'is_complete': True, 'is_shared': True,
                })

        dashboard_data['has_shared_devices'] = len(shared_creds) > 0

        # ── 3. 从 Redis 读取第三方缓存数据（使用L2缓存） ──
        pk_user_id = await _get_pk_user_for_dashboard(user_id, user_platforms, shared_creds)
        petkit_devices = []
        if pk_user_id:
            # 【优化】使用cache_manager读取L2缓存
            petkit_devices = await cache_manager.get_component_cache(pk_user_id, 'petkit_devices')
            if petkit_devices is None:
                # L2缓存miss，尝试从当前用户缓存回退
                petkit_devices = await cache_manager.get_component_cache(user_id, 'petkit_devices')
                if petkit_devices is not None:
                    # 回退命中，预热所有者缓存
                    await cache_manager.set_component_cache(pk_user_id, 'petkit_devices', petkit_devices)
                    logger.info(f"[CacheLog] user={user_id} PKT设备 回退命中 → 已预热所有者缓存")
                else:
                    logger.info(f"[CacheLog] user={user_id} PKT设备 双MISS → 返回空列表")
            else:
                logger.info(f"[CacheLog] user={user_id} PKT设备 HIT count={len(petkit_devices) if isinstance(petkit_devices, list) else '?'}")

            # 裁剪冗余数据
            if petkit_devices:
                petkit_devices = _trim_petkit_payload(petkit_devices)
        else:
            logger.info(f"[CacheLog] user={user_id} PKT设备 无pk_user_id(无PetKit配置)")

        cp_user_id = await _get_cp_user_for_dashboard(user_id, user_platforms, shared_creds)
        cloudpets_servings = {}
        cloudpets_plans = []
        if cp_user_id:
            # 【优化】使用cache_manager读取L2缓存
            cloudpets_servings = await cache_manager.get_component_cache(cp_user_id, 'cloudpets_servings')
            if cloudpets_servings is None:
                cloudpets_servings = await cache_manager.get_component_cache(user_id, 'cloudpets_servings')
                if cloudpets_servings is not None:
                    await cache_manager.set_component_cache(cp_user_id, 'cloudpets_servings', cloudpets_servings)
                    logger.info(f"[CacheLog] user={user_id} CP servings 回退命中")
                else:
                    logger.info(f"[CacheLog] user={user_id} CP servings 双MISS")
            else:
                logger.info(f"[CacheLog] user={user_id} CP servings HIT result={cloudpets_servings.get('result', '?') if isinstance(cloudpets_servings, dict) else '?'}")

            cloudpets_plans = await cache_manager.get_component_cache(cp_user_id, 'cloudpets_plans')
            if cloudpets_plans is None:
                cloudpets_plans = await cache_manager.get_component_cache(user_id, 'cloudpets_plans')
                if cloudpets_plans is not None:
                    await cache_manager.set_component_cache(cp_user_id, 'cloudpets_plans', cloudpets_plans)
                    logger.info(f"[CacheLog] user={user_id} CP plans 回退命中")
                else:
                    logger.info(f"[CacheLog] user={user_id} CP plans 双MISS")
            else:
                logger.info(f"[CacheLog] user={user_id} CP plans HIT count={len(cloudpets_plans) if isinstance(cloudpets_plans, list) else '?'}")
        else:
            logger.info(f"[CacheLog] user={user_id} CP 无cp_user_id(无CloudPets配置)")

        dashboard_data['petkit_devices'] = petkit_devices or []
        dashboard_data['cloudpets_servings'] = cloudpets_servings or {}
        dashboard_data['cloudpets_plans'] = cloudpets_plans or []

        # 【新增】Dashboard 数据汇总日志
        logger.info(
            f"[CacheLog] === Dashboard 数据总览 user={user_id} === "
            f"petkit_devices={len(petkit_devices) if petkit_devices else 0}台 | "
            f"cloudpets_servings={cloudpets_servings.get('result', '?') if isinstance(cloudpets_servings, dict) else '?'}次 | "
            f"cloudpets_plans={len(cloudpets_plans) if cloudpets_plans else 0}个 | "
            f"shared_creds_keys={list(shared_creds.keys()) if shared_creds else '无'}"
        )

        # ── 4. 体脂秤状态 + 今日统计（DB 查询，Redis 缓存 300s） ──
        scale_stats = await cache_manager.get_component_cache(user_id, 'scale_stats')
        if scale_stats is not None:
            dashboard_data['scale_stats'] = scale_stats
            dashboard_data['xiaomi_config'] = scale_stats.get('_xiaomi_config', False)
            logger.info(f"[CacheLog] user={user_id} 体脂秤统计 HIT")
        else:
            xiaomi_rec = user_platforms.get('xiaomi')
            dashboard_data['xiaomi_config'] = (
                (xiaomi_rec is not None and xiaomi_rec.is_complete) if xiaomi_rec else ('xiaomi' in shared_creds)
            )

            try:
                today_start = int(datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000)
                today_end = int(datetime.now().replace(hour=23, minute=59, second=59, microsecond=999999).timestamp() * 1000)

                # 【优化】使用单个SQL查询合并count和latest body_fat
                from sqlalchemy import text as sa_text
                combined_sql = sa_text("""
                    SELECT 
                        COUNT(*) as today_count,
                        (SELECT body_fat FROM weightrecord 
                         WHERE user_id = :uid AND timestamp >= :ts_start AND timestamp <= :ts_end AND body_fat IS NOT NULL
                         ORDER BY timestamp DESC LIMIT 1
                        ) as latest_body_fat
                    FROM weightrecord
                    WHERE user_id = :uid AND timestamp >= :ts_start AND timestamp <= :ts_end
                """)
                combined = session.exec(combined_sql.bindparams(
                    uid=user_id,
                    ts_start=today_start,
                    ts_end=today_end
                )).first()

                today_count = combined.today_count if combined else 0
                latest_fat = combined.latest_body_fat if combined else None

                scale_stats = {
                    'today_count': today_count,
                    'latest_body_fat': round(float(latest_fat), 1) if latest_fat is not None else None,
                    '_xiaomi_config': dashboard_data['xiaomi_config'],
                }

                # 【优化】缓存300秒（从60秒提升）
                await cache_manager.set_component_cache(user_id, 'scale_stats', scale_stats)
                logger.info(f"[CacheLog] user={user_id} 体脂秤统计 MISS → 已缓存300s")

                dashboard_data['scale_stats'] = {
                    'today_count': today_count,
                    'latest_body_fat': round(float(latest_fat), 1) if latest_fat is not None else None,
                }
            except Exception as e:
                logger.error(f'[Dashboard] 体脂秤统计失败: {e}')
                dashboard_data['scale_stats'] = {'today_count': 0, 'latest_body_fat': None}

        logger.info(f'[Dashboard] user={user_id} platforms={len(dashboard_data["device_platforms"])}')

        # 【架构重构】使用优化后的缓存策略：将查询结果写入Redis（TTL=300s）
        await cache_manager.set_dashboard_cache(user_id, dashboard_data)

        # 【优化】触发异步缓存预热（通知其他共享用户）
        if shared_creds:
            asyncio.create_task(
                _warmup_shared_users_cache(user_id, shared_creds, dashboard_data)
            )

        return dashboard_data
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取仪表板数据失败：{str(e)}")


def _trim_petkit_payload(devices: list) -> list:
    """裁剪 PetKit 设备响应，移除 verbose 的 raw_state 调试字段（可节省 60%+ 载荷）"""
    trimmed = []
    for dev in devices:
        if not isinstance(dev, dict):
            trimmed.append(dev)
            continue
        state = dev.get('state_summary')
        if state and isinstance(state, dict):
            state.pop('raw_state', None)
            state.pop('raw_state_str', None)
        # 移除 data 字段中的冗长原始数据
        data = dev.get('data')
        if data and isinstance(data, dict):
            data.pop('raw_data', None)
        trimmed.append(dev)
    return trimmed


# ============================================================================
# 通用辅助函数：从 get_current_user 提取 user_id（Token认证）
# ============================================================================
async def _get_shared_cache(key: str, user_id: int, platform: str):
    """【增强版】多级缓存回退机制

    缓存查找优先级：
    1. 当前用户自己的缓存 (user_{uid}_xxx) - 最快
    2. 设备所有者的权威缓存 (user_{owner}_xxx) - 回退源
    3. 返回 None - 触发从第三方API获取

    当从权威缓存回退时，自动预热当前用户的缓存（TTL缩短为1/2）
    确保下次访问可以直接命中自己的缓存，减少跨用户回退频率
    """
    # Level 1: 尝试读取当前用户的缓存
    cached = await redis_cache.get(key)
    if cached is not None:
        return cached

    # Level 2: 无缓存 → 检查是否通过分享访问 → 回退到所有者的权威缓存
    try:
        shared_creds_key = f"shared_creds:user_{user_id}"
        creds = await redis_cache.get(shared_creds_key)

        # 确认该用户确实是通过分享访问此平台的设备
        if creds and platform in creds:
            owner_id = await _get_first_user_with_platform(platform)

            if owner_id and owner_id != user_id:
                fallback_key = key.replace(f"user_{user_id}", f"user_{owner_id}")
                fallback_data = await redis_cache.get(fallback_key)

                if fallback_data is not None:
                    # 【预热】将权威数据复制到当前用户的缓存
                    # TTL使用较短的值（120s），避免过期数据长期滞留
                    await redis_cache.set(key, fallback_data, ttl=120)

                    logger.debug(
                        f"[SharedCache] 回退命中: user={user_id}, platform={platform}, "
                        f"owner={owner_id}, key={key}"
                    )
                    return fallback_data
                else:
                    logger.info(
                        f"[SharedCache] 权威缓存也为空: user={user_id}, platform={platform}, "
                        f"owner={owner_id} — 需要从第三方API获取"
                    )
    except Exception as e:
        logger.warning(f"[SharedCache] 回退查询失败: {e}")

    return None


# --- PetKit APIs ---
@app.get("/api/petkit/devices")
async def petkit_devices(current_user: User = Depends(get_current_user)):
    """Get PetKit devices for current user (带共享缓存回退)"""
    try:
        user_id = current_user.id
        # 优先读缓存（含共享回退）
        cached = await _get_shared_cache(build_user_cache_key(user_id, "petkit_devices"), user_id, "petkit")
        if cached is not None:
            return cached

        service, is_temp = await _get_petkit_for_user(user_id)
        if not service:
            return []

        try:
            devices = await service.get_devices()
            # 写当前用户缓存
            device_cache_key = build_user_cache_key(user_id, "petkit_devices")
            await redis_cache.set(device_cache_key, devices, ttl=300)
            logger.info(f"[CacheLog] 写入PKT缓存: user={user_id} key={device_cache_key} count={len(devices) if isinstance(devices, list) else '?'} TTL=300s")
            # 【修复】共享用户获取数据后，同步写入所有者的权威缓存
            # 确保 Dashboard（读所有者键）立即可见
            await _warm_owner_cache_if_shared(user_id, "petkit", device_cache_key, devices)
            return devices
        finally:
            await _release_service(service, is_temp)
    except Exception as e:
        logger.error(f"Failed to fetch PetKit devices: {e}")
        return []

@app.post("/api/petkit/clean")
async def petkit_clean(current_user: User = Depends(get_current_user)):
    """Clean litterbox for current user"""
    try:
        user_id = current_user.id
        service, is_temp = await _get_petkit_for_user(user_id)
        if not service:
            raise HTTPException(status_code=503, detail="PetKit credentials missing")

        try:
            result = await service.clean_litterbox(None)
            # 【写入式缓存】不删除所有缓存，而是更新受影响设备的缓存状态
            if result and result.get("device_id"):
                owner_id = await _get_first_user_with_platform("petkit")
                if owner_id:
                    await _update_petkit_cache_after_operation(
                        owner_id, user_id, result["device_id"], result.get("action", "clean")
                    )
            return result
        finally:
            await _release_service(service, is_temp)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Action failed: {str(e)}")

@app.post("/api/petkit/deodorize")
async def petkit_deodorize(current_user: User = Depends(get_current_user)):
    """Deodorize litterbox for current user"""
    try:
        user_id = current_user.id
        service, is_temp = await _get_petkit_for_user(user_id)
        if not service:
            raise HTTPException(status_code=503, detail="PetKit credentials missing")

        try:
            result = await service.deodorize_litterbox(None)
            # 【写入式缓存】不删除所有缓存，而是更新受影响设备的缓存状态
            if result and result.get("device_id"):
                owner_id = await _get_first_user_with_platform("petkit")
                if owner_id:
                    await _update_petkit_cache_after_operation(
                        owner_id, user_id, result["device_id"], result.get("action", "deodorize")
                    )
            return result
        finally:
            await _release_service(service, is_temp)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/petkit/stats")
async def petkit_daily_stats(device_id: Optional[str] = None, current_user: User = Depends(get_current_user)):
    """Get daily stats (accurate data, user-specific)"""
    try:
        user_id = current_user.id
        username, password = await _get_user_credentials(user_id, "petkit")

        if not username or not password:
            raise HTTPException(status_code=503, detail="PetKit credentials missing")

        if device_id == "null" or device_id == "":
            device_id = None

        cache_key = build_petkit_stats_cache_key(user_id, device_id or "default")
        cached_stats = await redis_cache.get(cache_key)
        if cached_stats:
            return cached_stats

        # Use existing service or create temp one
        if state.petkit and getattr(state.petkit, 'user_id', None) == user_id:
            service = state.petkit
        else:
            service = PetKitService(username, password, user_id=user_id)
            await service.initialize()

        stats = await service.get_daily_stats(device_id)

        # Close temp service if created
        if not (state.petkit and getattr(state.petkit, 'user_id', None) == user_id):
            await service.close()

        await redis_cache.set(cache_key, stats, ttl=180)
        return stats
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取统计数据失败：{str(e)}")

@app.get("/api/petkit/history")
async def petkit_history_stats(device_id: Optional[str] = None, days: int = 7, current_user: User = Depends(get_current_user)):
    """Get historical stats (user-specific)"""
    try:
        user_id = current_user.id
        username, password = await _get_user_credentials(user_id, "petkit")

        if not username or not password:
            raise HTTPException(status_code=503, detail="PetKit credentials missing")

        # Use existing service or create temp one
        if state.petkit and getattr(state.petkit, 'user_id', None) == user_id:
            service = state.petkit
        else:
            service = PetKitService(username, password, user_id=user_id)
            await service.initialize()

        result = await service.get_device_stats(device_id, days)

        # Close temp service if created
        if not (state.petkit and getattr(state.petkit, 'user_id', None) == user_id):
            await service.close()

        return result
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取历史统计失败: {str(e)}")


# ============================================================================
# 缓存监控API（管理员功能）
# ============================================================================

@app.get("/api/admin/cache/stats")
async def get_cache_stats(current_user: User = Depends(get_current_user)):
    """
    获取缓存命中率统计

    【权限】仅管理员可访问
    【返回】各层级缓存的命中率、命中次数、未命中次数
    """
    try:
        # 【简单权限检查】这里假设user_id=1是管理员，实际应基于角色系统
        if current_user.id != 1:
            raise HTTPException(status_code=403, detail="权限不足，仅管理员可访问")

        # 获取Dashboard缓存管理器统计
        cache_manager = get_dashboard_cache_manager(redis_cache)
        stats = cache_manager.get_hit_rate_stats()

        # 获取Redis缓存层统计
        redis_stats = redis_cache.get_stats()

        return {
            "dashboard_cache": stats,
            "redis_cache": redis_stats,
            "cache_ttl_config": CACHE_TTL,
            "timestamp": int(time.time() * 1000),
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取缓存统计失败: {str(e)}")


@app.post("/api/admin/cache/invalidate")
async def invalidate_cache(
    user_id: Optional[int] = None,
    components: Optional[List[str]] = None,
    current_user: User = Depends(get_current_user)
):
    """
    手动失效缓存（管理员功能）

    Args:
        user_id: 要失效的用户ID，None表示失效所有用户
        components: 要失效的组件列表，None表示失效所有
    """
    try:
        # 【权限检查】
        if current_user.id != 1:
            raise HTTPException(status_code=403, detail="权限不足，仅管理员可访问")

        cache_manager = get_dashboard_cache_manager(redis_cache)

        if user_id is None:
            # 失效所有用户缓存
            await cache_manager.invalidate_all_cache()
            return {"message": "已失效所有Dashboard缓存"}
        else:
            # 失效指定用户缓存
            await cache_manager.invalidate_user_cache(user_id, components)
            return {
                "message": f"已失效用户 {user_id} 的缓存",
                "user_id": user_id,
                "components": components or "all",
            }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"失效缓存失败: {str(e)}")


async def _warmup_shared_users_cache(owner_id: int, shared_creds: dict, dashboard_data: dict):
    """
    预热共享用户的Dashboard缓存

    当所有者（A）的Dashboard数据更新后，主动预热被分享者（B/C/D）的缓存
    使共享用户无需等待缓存miss即可看到最新数据

    Args:
        owner_id: 设备所有者的用户ID
        shared_creds: 共享凭据字典
        dashboard_data: 所有者的Dashboard数据
    """
    try:
        if not shared_creds:
            return

        from backend.app.models.models import DeviceShare
        from sqlmodel import select

        # 查询所有被分享者
        loop = asyncio.get_running_loop()
        def _query_recipients():
            with Session(engine) as s:
                shares = s.exec(
                    select(DeviceShare).where(
                        DeviceShare.from_user_id == owner_id,
                        DeviceShare.status == "accepted"
                    )
                ).all()
                return [sh.to_user_id for sh in shares if sh.to_user_id]

        recipients = await loop.run_in_executor(None, _query_recipients)
        if not recipients:
            return

        # 预热每个被分享者的缓存
        cache_manager = get_dashboard_cache_manager(redis_cache)

        logger.info(f"[CacheWarmup] 开始预热共享用户缓存: owner={owner_id}, recipients={recipients}")

        for uid in recipients:
            try:
                # 为被分享者构建Dashboard数据（复用所有者的数据）
                user_data = dashboard_data.copy()

                # 预热L1缓存
                await cache_manager.set_dashboard_cache(uid, user_data)

                logger.debug(f"[CacheWarmup] 预热完成: owner={owner_id} → recipient={uid}")
            except Exception as e:
                logger.warning(f"[CacheWarmup] 预热失败: owner={owner_id} → recipient={uid}: {e}")

        logger.info(f"[CacheWarmup] ✓ 共享用户缓存预热完成: {len(recipients)} 个用户")
    except Exception as e:
        logger.error(f"[CacheWarmup] 共享用户缓存预热异常: {e}")

@app.get("/api/petkit/devices-stats")
async def petkit_devices_with_stats(current_user: User = Depends(get_current_user)):
    """Get devices with stats (cached, user-specific)"""
    try:
        user_id = current_user.id
        cache_key = build_user_cache_key(user_id, "petkit_devices_with_stats")
        cached_data = await redis_cache.get(cache_key)
        if cached_data:
            return cached_data

        # Initialize service for this user if needed
        username, password = await _get_user_credentials(user_id, "petkit")

        if not username or not password:
            raise HTTPException(status_code=503, detail="PetKit credentials missing")

        # Use existing service or create temp one
        if state.petkit and getattr(state.petkit, 'user_id', None) == user_id:
            service = state.petkit
        else:
            service = PetKitService(username, password, user_id=user_id)
            await service.initialize()

        devices = await service.get_devices()
        result = []
        for device in devices:
            device_id = getattr(device, 'id', '') if hasattr(device, 'id') else ''
            if device_id:
                stats_cache_key = build_petkit_stats_cache_key(user_id, device_id)
                stats = await redis_cache.get(stats_cache_key)
                if not stats:
                    stats = await service.get_daily_stats(device_id)
                    await redis_cache.set(stats_cache_key, stats, ttl=60)

                device_dict = device if isinstance(device, dict) else {
                    "id": device_id, "name": getattr(device, 'name', 'Unknown'),
                    "type": getattr(device, 'type', 'Unknown'), "data": getattr(device, 'data', {})
                }
                if isinstance(stats, dict):
                    existing_summary = device_dict.get('state_summary', {})
                    merged_summary = {**existing_summary, **stats}
                    device_dict['state_summary'] = merged_summary
                result.append(device_dict)
            else:
                result.append(device)

        # Close temp service if created
        if not (state.petkit and getattr(state.petkit, 'user_id', None) == user_id):
            await service.close()

        await redis_cache.set(cache_key, result, ttl=60)

        # 【修复】同步写入基础 petkit_devices 缓存（供 /api/dashboard/data 读取）
        # devices-stats 接口被 litterbox 二级页面调用，但原来只写 _with_stats key
        # 导致 dashboard 接口读取 user_{uid}_petkit_devices 时为空！
        base_cache_key = build_user_cache_key(user_id, "petkit_devices")
        await redis_cache.set(base_cache_key, result, ttl=300)
        logger.info(f"[PetKit] devices-stats 已同步写入基础缓存: {base_cache_key}, {len(result)} 台设备")

        return result
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取设备和统计数据失败：{str(e)}")

# --- CloudPets APIs ---
@app.get("/api/cloudpets/servings_today")
async def cloudpets_servings_today(current_user: User = Depends(get_current_user)):
    """Get today's servings for current user (带共享缓存回退)"""
    try:
        user_id = current_user.id
        cache_key = build_user_cache_key(user_id, "cloudpets_servings")
        cached = await _get_shared_cache(cache_key, user_id, "cloudpets")
        if cached is not None:
            return cached

        service, is_temp = await _get_cloudpets_for_user(user_id)
        if not service:
            return {"result": 0}

        try:
            result = await service.get_servings_today()
        finally:
            await _release_service(service, is_temp)

        # 【修复】不缓存错误响应（如 business logic 401），避免缓存污染
        if isinstance(result, dict) and str(result.get("code")) in ("401", "500", "403"):
            logger.warning(f"[CacheLog] 跳过缓存 CP servings 错误响应: user={user_id} code={result.get('code')}")
        else:
            await redis_cache.set(cache_key, result, ttl=120)
            logger.info(f"[CacheLog] 写入CP servings缓存: user={user_id} key={cache_key} result={result.get('result', '?')} TTL=120s")
            # 【修复】共享用户预热所有者权威缓存
            await _warm_owner_cache_if_shared(user_id, "cloudpets", cache_key, result)
        return result
    except Exception as e:
        logger.error(f"Failed to get servings: {e}")
        return {"result": 0}

@app.post("/api/cloudpets/feed")
async def cloudpets_manual_feed(amount: int = 1, current_user: User = Depends(get_current_user)):
    """Manual feed for current user"""
    try:
        user_id = current_user.id
        service, is_temp = await _get_cloudpets_for_user(user_id)
        if not service:
            raise HTTPException(status_code=503, detail="CloudPets credentials missing")

        try:
            result = await service.manual_feed(amount)
            # 【写入式缓存】投喂成功后，递增缓存中的今日投喂次数，不删除整个缓存
            await _update_cloudpets_servings_cache_after_feed(user_id, amount)
            return result
        finally:
            await _release_service(service, is_temp)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Feed failed: {str(e)}")

@app.get("/api/cloudpets/plans", response_model=List[CloudPetsPlan])
async def cloudpets_get_plans(current_user: User = Depends(get_current_user)):
    """Get feeding plans for current user (带共享缓存回退)"""
    try:
        user_id = current_user.id
        cache_key = build_user_cache_key(user_id, "cloudpets_plans")
        cached = await _get_shared_cache(cache_key, user_id, "cloudpets")
        if cached is not None:
            return cached

        service, is_temp = await _get_cloudpets_for_user(user_id)
        if not service:
            return []

        try:
            plans = await service.get_feeding_plans()
        finally:
            await _release_service(service, is_temp)

        if isinstance(plans, list) and len(plans) > 0:
            await redis_cache.set(cache_key, plans, ttl=300)
            logger.info(f"[CacheLog] 写入CP plans缓存: user={user_id} key={cache_key} count={len(plans)} TTL=300s")
            # 【修复】共享用户预热所有者权威缓存
            await _warm_owner_cache_if_shared(user_id, "cloudpets", cache_key, plans)
        elif isinstance(plans, dict) and str(plans.get("code")) in ("401", "500", "403"):
            logger.warning(f"[CacheLog] 跳过缓存 CP plans 错误响应: user={user_id} code={plans.get('code')}")
        else:
            await redis_cache.set(cache_key, plans, ttl=60)
            logger.info(f"[CacheLog] 写入CP plans缓存(少量/空): user={user_id} key={cache_key} count={len(plans) if isinstance(plans, list) else '?'} TTL=60s")
            await _warm_owner_cache_if_shared(user_id, "cloudpets", cache_key, plans)
        return plans
    except Exception as e:
        logger.error(f"Failed to get plans: {e}")
        return []

async def _write_through_cloudpets_plans(actor_user_id: int, plans: list, ttl: int = 300):
    """
    【写入式缓存】将最新的计划列表写入 actor 和 owner 的缓存 key。
    替代 _invalidate_cloudpets_owner_caches 的"删除全部"策略。
    """
    try:
        from backend.app.utils.redis_cache import redis_cache
        cache_key = build_user_cache_key(actor_user_id, "cloudpets_plans")
        await redis_cache.set(cache_key, plans, ttl=ttl)
        await _warm_owner_cache_if_shared(actor_user_id, "cloudpets", cache_key, plans)
        logger.info(f"[WriteCache] CloudPets plans 已写入: actor={actor_user_id}, count={len(plans) if plans else 0}")
    except Exception as e:
        logger.warning(f"[WriteCache] CloudPets plans 写入失败（保留原数据）: {e}")


@app.post("/api/cloudpets/plans", response_model=CloudPetsPlan)
async def cloudpets_add_plan(plan: CloudPetsPlan, current_user: User = Depends(get_current_user)):
    """Add feeding plan for current user"""
    try:
        user_id = current_user.id
        service, is_temp = await _get_cloudpets_for_user(user_id)
        if not service:
            raise HTTPException(status_code=503, detail="CloudPets credentials missing")

        try:
            result = await service.add_feeding_plan(plan)
        finally:
            await _release_service(service, is_temp)

        # 【写入式缓存】新增计划后立即重新获取最新计划列表并缓存
        # 替代 _invalidate_cloudpets_owner_caches（删除全部）
        if result:
            fresh_service, fresh_is_temp = await _get_cloudpets_for_user(user_id)
            if fresh_service:
                try:
                    fresh_plans = await fresh_service.get_feeding_plans()
                    if isinstance(fresh_plans, list):
                        await _write_through_cloudpets_plans(user_id, fresh_plans)
                finally:
                    await _release_service(fresh_service, fresh_is_temp)
        return result
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Add plan failed: {str(e)}")

@app.put("/api/cloudpets/plans/{plan_id}", response_model=CloudPetsPlan)
async def cloudpets_update_plan(plan_id: str, plan: CloudPetsPlan, current_user: User = Depends(get_current_user)):
    """Update feeding plan for current user"""
    try:
        user_id = current_user.id
        service, is_temp = await _get_cloudpets_for_user(user_id)
        if not service:
            raise HTTPException(status_code=503, detail="CloudPets credentials missing")

        try:
            result = await service.update_feeding_plan(plan_id, plan)
        finally:
            await _release_service(service, is_temp)

        # 【写入式缓存】更新计划后立即重新获取最新计划列表并缓存
        # 替代 _invalidate_cloudpets_owner_caches（删除全部）
        if result:
            fresh_service, fresh_is_temp = await _get_cloudpets_for_user(user_id)
            if fresh_service:
                try:
                    fresh_plans = await fresh_service.get_feeding_plans()
                    if isinstance(fresh_plans, list):
                        await _write_through_cloudpets_plans(user_id, fresh_plans)
                finally:
                    await _release_service(fresh_service, fresh_is_temp)
        return result
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Update plan failed: {str(e)}")

@app.delete("/api/cloudpets/plans/{plan_id}")
async def cloudpets_delete_plan(plan_id: str, current_user: User = Depends(get_current_user)):
    """Delete feeding plan for current user"""
    try:
        user_id = current_user.id
        service, is_temp = await _get_cloudpets_for_user(user_id)
        if not service:
            raise HTTPException(status_code=503, detail="CloudPets credentials missing")

        try:
            result = await service.delete_feeding_plan(plan_id)
        finally:
            await _release_service(service, is_temp)

        # 【写入式缓存】删除计划后立即重新获取最新计划列表并缓存
        if result:
            fresh_service, fresh_is_temp = await _get_cloudpets_for_user(user_id)
            if fresh_service:
                try:
                    fresh_plans = await fresh_service.get_feeding_plans()
                    if isinstance(fresh_plans, list):
                        await _write_through_cloudpets_plans(user_id, fresh_plans)
                finally:
                    await _release_service(fresh_service, fresh_is_temp)
        return result
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Delete plan failed: {str(e)}")

@app.get("/api/cloudpets/feeder/status")
async def cloudpets_feeder_status(current_user: User = Depends(get_current_user)):
    """Get feeder status for current user"""
    try:
        user_id = current_user.id
        service, is_temp = await _get_cloudpets_for_user(user_id)
        if not service:
            return {"status": "not_configured"}

        try:
            return await service.get_feeder_status()
        finally:
            await _release_service(service, is_temp)
    except Exception as e:
        logger.error(f"Failed to get feeder status: {e}")
        return {"status": "error"}

# --- Auth APIs ---

@app.get("/api/auth/check-config")
async def check_user_config(current_user: User = Depends(get_current_user)):
    """Check if current user has devices configured"""
    try:
        uid = current_user.id
        from backend.app.utils.config_manager import get_user_devices
        user_devices = await get_user_devices(uid)
        has_devices = len(user_devices) > 0
        return {"has_configured": has_devices, "device_count": len(user_devices),
                "message": f"已添加 {len(user_devices)} 个设备" if has_devices else "请先添加设备"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"检查配置失败: {str(e)}")

# 【已移动】get_current_user, hash_token, generate_session_token, wx_code2session,
# _load_global_configs, _ensure_global_config 已移至第 497 行 Dashboard 端点之前
# 以避免 NameError: name 'get_current_user' is not defined







# --- 接口 A：首次账密登录 + 绑定 OpenID ---
class BindLoginRequest(BaseModel):
    account: str       # 手机号
    password: str      # 明文密码
    code: str          # wx.login() 返回的临时 code
    force_bind: bool = False  # 是否强制改绑（忽略冲突直接覆盖）
    skip_bind: bool = False   # 是否跳过openid绑定（拒绝改绑时的登录，不更新User.openid）

class BindLoginResponse(BaseModel):
    token: str
    user_id: int
    phone_number: str
    openid: str
    nickname: Optional[str] = None
    is_new_user: bool = False
    openid_bound: bool = True  # 仅 skip_bind=True 时为 False，标识此登录未绑定openid

@app.post("/api/auth/bind", response_model=BindLoginResponse)
async def auth_bind_login(request: BindLoginRequest, session: Session = Depends(get_session)):
    """首次账密登录激活绑定"""
    account = request.account.strip()
    password = request.password.strip()
    code = request.code.strip()

    # --- 1. 参数校验 ---
    if not account or len(account) != 11 or not account.isdigit():
        raise HTTPException(status_code=400, detail="请输入正确的11位手机号")
    if not password or len(password) < 4:
        raise HTTPException(status_code=400, detail="密码长度不能少于4位")
    if not code:
        raise HTTPException(status_code=400, detail="缺少微信登录凭证")

    # --- 2. 向微信换取 openid ---
    wx_data = await wx_code2session(code)
    openid = wx_data["openid"]
    new_session_key = wx_data["session_key"]
    unionid = wx_data.get("unionid")

    if not openid:
        raise HTTPException(status_code=400, detail="获取微信 OpenID 失败")

    # --- 3. 查找或创建用户 ---
    user = session.exec(select(User).where(User.phone_number == account)).first()
    is_new_user = False

    if user:
        # 已有用户 → 校验密码
        if not user.password_hash:
            # 用户之前可能用手机号免密登录过，尚无密码 → 直接设置密码
            user.password_hash = hash_password(password)
            session.add(user)
            session.commit()
            session.refresh(user)
            logger.info(f"用户 {account} 首次设置密码")
        elif not verify_password(password, user.password_hash):
            raise HTTPException(status_code=401, detail="手机号或密码错误")
    else:
        # 新用户注册
        is_new_user = True
        user = User(
            phone_number=account,
            password_hash=hash_password(password),
            nickname=f"用户{account[-4:]}",
        )
        session.add(user)
        session.commit()
        session.refresh(user)
        logger.info(f"新用户注册: {account}, ID: {user.id}")

    # --- 3.5 记录隐私协议同意时间 ---
    if not user.privacy_consent_at:
        user.privacy_consent_at = int(time.time() * 1000)

    # --- 4. 设备绑定冲突检测 ---
    # 此 openid 是否已绑定到其他用户？
    old_user = session.exec(
        select(User).where(User.openid == openid, User.id != user.id)
    ).first()
    has_conflict = old_user is not None

    if has_conflict and not request.force_bind and not request.skip_bind:
        # 冲突且未指定策略 → 返回 409 让前端弹窗确认
        masked_phone = old_user.phone_number
        if masked_phone and len(masked_phone) >= 7:
            masked_phone = masked_phone[:3] + '****' + masked_phone[-4:]
        raise HTTPException(
            status_code=409,
            detail={
                "code": "DEVICE_BOUND",
                "message": "当前设备已绑定其他账号",
                "bound_user": {
                    "phone_masked": masked_phone,
                    "nickname": old_user.nickname or '',
                },
            }
        )

    # --- 5. 建立 / 更新 OpenID 绑定 ---
    if request.skip_bind:
        # 用户拒绝改绑：正常登录但不更新 openid 绑定
        logger.info(f"用户 {user.id} 跳过openid绑定，原有绑定关系保持不变")
    else:
        # 正常绑定 / 强制改绑
        if has_conflict and request.force_bind:
            # 【修复】必须先清空旧用户的 openid 并 commit，
            # 再设置新用户的 openid，避免 UNIQUE(openid) 冲突。
            # 此前两次写操作在同一个 commit 中存在隐式竞态。
            old_user.openid = None
            old_user.unionid = None
            old_user.session_key = None
            old_user.updated_at = int(time.time() * 1000)
            session.add(old_user)
            session.commit()
            logger.info(f"openid 强制换绑：旧用户 {old_user.id} 的绑定已清除")

        # 对当前用户落库 openid
        user.openid = openid
        user.session_key = new_session_key
        if unionid:
            user.unionid = unionid
        logger.info(f"OpenID 绑定完成: user_id={user.id}, openid={openid[-8:]}...")

    user.updated_at = int(time.time() * 1000)
    session.add(user)
    session.commit()
    session.refresh(user)

    # --- 6. 签发会话 Token
    raw_token, token_hash, expires_at = await generate_session_token()
    user.token_hash = token_hash
    user.token_expires_at = expires_at
    session.add(user)
    session.commit()
    session.refresh(user)

    return BindLoginResponse(
        token=raw_token,
        user_id=user.id,
        phone_number=user.phone_number,
        openid=openid,
        nickname=user.nickname,
        is_new_user=is_new_user,
        openid_bound=not request.skip_bind,
    )


# --- 接口 B：静默免密登录 ---
class SilentLoginRequest(BaseModel):
    code: str  # wx.login() 返回的临时 code

class SilentLoginResponse(BaseModel):
    token: str
    user_id: int
    phone_number: str
    openid: str
    nickname: Optional[str] = None

@app.post("/api/auth/silent-login", response_model=SilentLoginResponse)
async def auth_silent_login(request: SilentLoginRequest, session: Session = Depends(get_session)):
    """静默免密登录（仅依赖 wx.login code）"""
    code = request.code.strip()

    if not code:
        raise HTTPException(status_code=400, detail="缺少微信登录凭证")

    # --- 1. 向微信换取 openid ---
    wx_data = await wx_code2session(code)
    openid = wx_data["openid"]
    new_session_key = wx_data["session_key"]
    unionid = wx_data.get("unionid")

    if not openid:
        raise HTTPException(status_code=400, detail="获取微信 OpenID 失败")

    # --- 2. 按 openid 直接查 user 表 ---
    user = session.exec(select(User).where(User.openid == openid)).first()

    if not user:
        # 未绑定 → 返回特定错误码，引导前端走账密登录
        raise HTTPException(
            status_code=401,
            detail={
                "code": "UNBOUND",
                "message": "该微信尚未绑定账号，请先使用手机号+密码登录完成绑定",
            },
        )

    # --- 3. 更新 session_key ---
    user.session_key = new_session_key
    if unionid:
        user.unionid = unionid
    user.updated_at = int(time.time() * 1000)
    session.add(user)
    session.commit()
    session.refresh(user)

    # --- 4. 签发会话 Token
    raw_token, token_hash, expires_at = await generate_session_token()
    user.token_hash = token_hash
    user.token_expires_at = expires_at
    session.add(user)
    session.commit()
    session.refresh(user)

    return SilentLoginResponse(
        token=raw_token,
        user_id=user.id,
        phone_number=user.phone_number,
        openid=openid,
        nickname=user.nickname,
    )


# --- 接口 C：Token 无感刷新 ---
class RefreshTokenRequest(BaseModel):
    code: str  # wx.login() 返回的临时 code（用于换取 openid）
    # 【可选】传旧 token 便于后端复用 token_hash 关系，避免无谓的 token 轮换
    old_token: Optional[str] = None

class RefreshTokenResponse(BaseModel):
    token: str
    user_id: int
    phone_number: str
    openid: str
    nickname: Optional[str] = None
    refreshed: bool  # True=签发了新 token, False=复用旧 token

@app.post("/api/auth/refresh", response_model=RefreshTokenResponse)
async def auth_refresh_token(request: RefreshTokenRequest, session: Session = Depends(get_session)):
    """
    【Token 无感刷新】专门为前端"401 静默重连"设计

    流程：
    1. 用 wx.login code 换取 openid
    2. 通过 openid 查 user
    3. 若前端传了 old_token 且与 DB 中的 token_hash 匹配 → 检查是否需要续期
       - 距离过期超过阈值 → 直接返回旧 token（不轮换，避免前端缓存失效）
       - 距离过期不足阈值 → 签发新 token 并轮换
       - 旧 token 已被 DB 替换（其他设备刷新过）→ 签发新 token
    4. 若未传 old_token → 走与 silent-login 一致的流程
    """
    code = (request.code or "").strip()
    if not code:
        raise HTTPException(status_code=400, detail="缺少微信登录凭证")

    # 1. 换取 openid
    wx_data = await wx_code2session(code)
    openid = wx_data["openid"]
    new_session_key = wx_data["session_key"]
    unionid = wx_data.get("unionid")

    if not openid:
        raise HTTPException(status_code=400, detail="获取微信 OpenID 失败")

    # 2. 查 user
    user = session.exec(select(User).where(User.openid == openid)).first()
    if not user:
        raise HTTPException(
            status_code=401,
            detail={
                "code": "UNBOUND",
                "message": "该微信尚未绑定账号，请先使用手机号+密码登录完成绑定",
            },
        )

    now = int(time.time() * 1000)

    # 3. 决定是否复用旧 token
    refreshed = True
    if request.old_token:
        old_token_hash = hash_token(request.old_token)
        if user.token_hash == old_token_hash and user.token_expires_at and user.token_expires_at > now:
            # 旧 token 仍然有效且未被轮换 → 检查是否需要续期
            token_lifetime_ms = await _get_token_expire_ms()
            refresh_threshold_ms = min(_TOKEN_REFRESH_THRESHOLD_MS, token_lifetime_ms // 4)
            if user.token_expires_at - now >= refresh_threshold_ms:
                # 距离过期还很长 → 复用旧 token，不做无谓轮换
                # 【修复】复用路径也延长过期时间，避免 token 因不轮换而过期
                user.token_expires_at = now + token_lifetime_ms
                logger.debug(
                    f"[Auth] /refresh 复用旧 token: user_id={user.id}, "
                    f"new_expiry_in={token_lifetime_ms // 3600000}h"
                )
                user.session_key = new_session_key
                if unionid:
                    user.unionid = unionid
                user.updated_at = now
                session.add(user)
                session.commit()
                return RefreshTokenResponse(
                    token=request.old_token,
                    user_id=user.id,
                    phone_number=user.phone_number,
                    openid=openid,
                    nickname=user.nickname,
                    refreshed=False,
                )

    # 4. 走 token 轮换/续期流程
    user.session_key = new_session_key
    if unionid:
        user.unionid = unionid
    raw_token, token_hash, expires_at = await generate_session_token()
    user.token_hash = token_hash
    user.token_expires_at = expires_at
    user.updated_at = now
    session.add(user)
    session.commit()
    session.refresh(user)

    return RefreshTokenResponse(
        token=raw_token,
        user_id=user.id,
        phone_number=user.phone_number,
        openid=openid,
        nickname=user.nickname,
        refreshed=True,
    )


# /api/config/* 端点已废弃，设备配置管理请使用 /api/devices/* 系列 API


# --- Device Management APIs ---
from backend.app.utils.config_manager import get_user_devices, delete_device
from backend.app.utils.config_manager import get_config_from_db, set_config_to_db as set_config_db


class ScaleBindRequest(BaseModel):
    device_id: str  # BLE MAC address, e.g. "XX:XX:XX:XX:XX:XX"
    device_name: str  # BLE device name


class AddDeviceRequest(BaseModel):
    device_type: str
    device_name: Optional[str] = None
    platform: str
    account: str
    password: str

class DeviceResponse(BaseModel):
    device_key: str
    device_type: str
    device_name: Optional[str]
    platform: str
    status: str

class ScaleBindResponse(BaseModel):
    device_key: str
    device_id: str
    device_name: str
    status: str


@app.post("/api/devices/scale/bind", response_model=ScaleBindResponse)
async def bind_scale_device(request: ScaleBindRequest, current_user: User = Depends(get_current_user)):
    """Bind a BLE scale device to current user account — no cloud credentials needed"""
    uid = current_user.id
    ble_device_id = request.device_id.strip().lower()
    ble_device_name = request.device_name.strip()

    if not ble_device_id:
        raise HTTPException(status_code=400, detail="设备ID不能为空")

    try:
        # Step 1: 防重复校验 — 查询该用户是否已绑定同一BLE设备
        existing_id = await get_config_from_db(
            key='ble_device_id', user_id=uid, platform='xiaomi'
        )
        if existing_id and existing_id == ble_device_id:
            raise HTTPException(status_code=409, detail="无法重复添加同一蓝牙设备")

        # Step 2: 校验是否已绑定了体脂秤（一个用户只能有一个）
        from backend.app.utils.config_manager import get_user_devices
        existing_devices = await get_user_devices(uid, platform='xiaomi')
        if existing_devices:
            raise HTTPException(status_code=409, detail="已绑定体脂秤，请先删除现有设备再重新绑定")

        # Step 3: 存储体脂秤绑定信息 — 使用新存储规则：device_name=蓝牙名，仅存ble_address
        from backend.app.utils.config_manager import add_ble_device
        device_key = await add_ble_device(uid, ble_device_id, ble_device_name)

        # Step 4: 清除仪表盘缓存 + 设备缓存
        from backend.app.utils.device_cache import device_cache
        await device_cache.invalidate_user(uid)
        # 【清理】移除遗留的 _dashboard_combined_data 键（已不再使用）
        for cache_key in [
            build_user_cache_key(uid, 'cloudpets_servings'),
            build_user_cache_key(uid, 'cloudpets_plans'),
            build_user_cache_key(uid, 'petkit_devices'),
        ]:
            await redis_cache.delete(cache_key)

        logger.info(f"体脂秤绑定成功: user={uid}, device={ble_device_id}, name={ble_device_name}")

        return ScaleBindResponse(
            device_key=f"xiaomi_{ble_device_name}",
            device_id=ble_device_id,
            device_name=ble_device_name,
            status="active",
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"体脂秤绑定失败: {e}")
        raise HTTPException(status_code=500, detail=f"体脂秤绑定失败: {str(e)}")


@app.get("/api/devices/scale/bound")
async def get_bound_scale_device(current_user: User = Depends(get_current_user)):
    """获取当前用户已绑定的体脂秤 BLE 设备信息"""
    uid = current_user.id
    try:
        ble_device_id = await get_config_from_db(
            key='ble_device_id', user_id=uid, platform='xiaomi'
        )
        ble_device_name = await get_config_from_db(
            key='ble_device_name', user_id=uid, platform='xiaomi'
        )

        if not ble_device_id:
            return {"bound": False, "device_id": None, "device_name": None}

        return {
            "bound": True,
            "device_id": ble_device_id,
            "device_name": ble_device_name or "小米体脂秤",
        }
    except Exception as e:
        logger.error(f"获取体脂秤绑定信息失败: {e}")
        return {"bound": False, "device_id": None, "device_name": None}


@app.post("/api/devices/add", response_model=DeviceResponse)
async def add_device_api(request: AddDeviceRequest, current_user: User = Depends(get_current_user)):
    """Add device to current user account — 先验证凭据有效，再持久化到DB"""
    uid = current_user.id
    try:
        # Step 1: 验证凭据（platform='xiaomi'=体脂秤，跳过云验证）
        token = ''
        is_scale = request.platform == 'xiaomi'
        if is_scale:
            init_ok = True
        else:
            init_ok = await _init_service_for_user(
                request.platform, uid, request.account, request.password
            )
            if init_ok:
                # 从 Redis 读取刚刚保存的 token/session
                from backend.app.utils.redis_cache import redis_cache
                if request.platform == "petkit":
                    session_data = await redis_cache.get(build_session_cache_key("petkit", uid))
                    if session_data:
                        token = json.dumps(session_data)
                        logger.info(f"[AddDevice] PetKit token 已从 Redis 提取: user={uid}")
                elif request.platform == "cloudpets":
                    redis_token = await redis_cache.get(build_session_cache_key("cloudpets", uid))
                    if redis_token:
                        token = redis_token
                        logger.info(f"[AddDevice] CloudPets token 已从 Redis 提取: user={uid}")
                if not token:
                    logger.warning(f"[AddDevice] {request.platform} token 为空，user={uid} 的设备配置组将 is_complete=False")
        if not init_ok:
            raise HTTPException(
                status_code=400,
                detail=f"{request.platform} 登录失败：账号或密码错误，请检查后重试",
            )

        # Step 2: 持久化到 DB
        from backend.app.utils.config_manager import add_cloud_device, add_ble_device
        if is_scale:
            device_key = await add_ble_device(uid, request.account, request.device_name or 'MIBFS')
        else:
            device_key = await add_cloud_device(
                user_id=uid, platform=request.platform,
                account=request.account, password=request.password,
                token=token,
                device_name=request.device_name,
            )

        # Step 3: 清除缓存（泛化键，不硬编码平台名）
        from backend.app.utils.device_cache import device_cache
        await device_cache.invalidate_user(uid)
        # 【清理】移除遗留的 _dashboard_combined_data 键
        await redis_cache.delete(build_user_cache_key(uid, 'petkit_devices'))
        await redis_cache.delete(build_user_cache_key(uid, 'cloudpets_servings'))
        await redis_cache.delete(build_user_cache_key(uid, 'cloudpets_plans'))
        # 【修复】设备新增可能改变"首个配置用户"，使缓存同步失效
        if request.platform in ('petkit', 'cloudpets'):
            await redis_cache.delete(build_platform_first_user_cache_key(request.platform))
        # 【修复】失效Dashboard缓存，确保返回主页时能看到新设备
        await redis_cache.delete(build_dashboard_cache_key(uid))
        logger.info(f"[AddDevice] 缓存已清除: user={uid}, dashboard_cache=已失效")

        return DeviceResponse(
            device_key=device_key,
            device_type=request.device_type,
            device_name=request.device_name or f"{request.platform}_device",
            platform=request.platform,
            status="active",
        )
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"添加设备失败：{str(e)}")

@app.delete("/api/devices/{device_key}")
async def delete_device_api(device_key: str, current_user: User = Depends(get_current_user)):
    """Delete device from current user account (with confirmation)"""
    uid = current_user.id
    try:
        # 检查是否为共享设备（被分享者无权删除）
        from backend.app.models.models import SharedDeviceConfig
        from backend.app.models.db import engine
        from sqlmodel import select
        with Session(engine) as _s:
            shared = _s.exec(
                select(SharedDeviceConfig).where(
                    SharedDeviceConfig.to_user_id == uid,
                    SharedDeviceConfig.device_key == device_key,
                )
            ).first()
            if shared:
                raise HTTPException(status_code=403, detail="共享设备不支持删除操作，请联系分享者处理")

        # 使用新存储规则：按 platform 即可唯一定位
        platform = device_key.split('_')[0] if '_' in device_key else device_key

        if platform == 'xiaomi':
            # 体脂秤：软删除 BLE 配置 + 清除家庭成员
            from backend.app.utils.config_manager import delete_device_by_platform
            try:
                await delete_device_by_platform(uid, 'xiaomi')
            except Exception:
                pass
            try:
                from sqlmodel import select
                from backend.app.models.models import FamilyMember
                from backend.app.models.db import engine
                with Session(engine) as session:
                    stmt = select(FamilyMember).where(
                        FamilyMember.user_id == uid,
                        FamilyMember.is_active == True
                    )
                    members = session.exec(stmt).all()
                    for m in members:
                        m.is_active = False
                    session.commit()
            except Exception:
                pass
        else:
            from backend.app.utils.config_manager import delete_device_by_platform
            success = await delete_device_by_platform(uid, platform)
            if not success:
                # 兼容旧 device_key 格式
                success = await delete_device(uid, device_key)
                if not success:
                    raise HTTPException(status_code=404, detail="设备不存在")

        # Clear all caches
        from backend.app.utils.device_cache import device_cache
        await device_cache.invalidate_user(uid)
        await redis_cache.delete(build_user_cache_key(uid, 'cloudpets_servings'))
        await redis_cache.delete(build_user_cache_key(uid, 'cloudpets_plans'))
        await redis_cache.delete(build_user_cache_key(uid, 'petkit_devices'))
        # 【修复】设备删除可能改变"首个配置用户"
        platform = device_key.split('_')[0] if '_' in device_key else device_key
        if platform in ('petkit', 'cloudpets'):
            await redis_cache.delete(build_platform_first_user_cache_key(platform))
        # 【修复】失效Dashboard缓存和共享凭据缓存
        await redis_cache.delete(build_dashboard_cache_key(uid))
        await redis_cache.delete(build_shared_creds_cache_key(uid))
        logger.info(f"[DeleteDevice] 缓存已清除: user={uid}, dashboard_cache=已失效, shared_creds=已失效")

        return {"status": "success", "message": "设备删除成功", "device_key": device_key}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"删除设备失败：{str(e)}")

# --- System Config APIs ---
from backend.app.utils.config_manager import get_config_from_db, set_config_to_db

class SystemConfigRequest(BaseModel):
    platform: str
    account: str
    password: str

class SystemConfigResponse(BaseModel):
    cloudpets_account: Optional[str] = None
    cloudpets_password: Optional[str] = None
    petkit_account: Optional[str] = None
    petkit_password: Optional[str] = None
@app.get("/api/system/config", response_model=SystemConfigResponse)
async def get_system_config():
    """Get system configuration (passwords masked)"""
    try:
        # Get first user ID for each platform
        cp_user = await _get_first_user_with_platform("cloudpets")
        pk_user = await _get_first_user_with_platform("petkit")
        config = SystemConfigResponse()

        if cp_user:
            config.cloudpets_account = await get_config_from_db("account", user_id=cp_user, platform="cloudpets")
            has_pwd = await get_config_from_db("password", user_id=cp_user, platform="cloudpets")
            config.cloudpets_password = "********" if has_pwd else None

        if pk_user:
            config.petkit_account = await get_config_from_db("account", user_id=pk_user, platform="petkit")
            has_pwd = await get_config_from_db("password", user_id=pk_user, platform="petkit")
            config.petkit_password = "********" if has_pwd else None

        return config
    except Exception as e:
        logger.error(f"Failed to get config: {e}")
        raise HTTPException(status_code=500, detail=f"获取配置失败：{str(e)}")

@app.post("/api/system/config")
async def save_system_config(request: SystemConfigRequest):
    """Save system configuration for a platform"""
    try:
        # Find or create user for this platform
        user_id = await _get_first_user_with_platform(request.platform)
        if not user_id:
            # Create a default user if none exists
            from backend.app.models.models import User
            from backend.app.models.db import engine
            from sqlmodel import Session
            loop = asyncio.get_running_loop()
            def _create_user():
                with Session(engine) as session:
                    user = User(phone_number="00000000000", nickname="系统用户")
                    session.add(user)
                    session.commit()
                    session.refresh(user)
                    return user.id
            user_id = await loop.run_in_executor(None, _create_user)

        # Save config
        await set_config_to_db("account", user_id, request.account, is_encrypted=True, platform=request.platform)
        await set_config_to_db("password", user_id, request.password, is_encrypted=True, platform=request.platform)

        # Re-initialize service
        await _init_service_for_user(request.platform, user_id, request.account, request.password)

        return {"message": "配置保存成功", "platform": request.platform}
    except Exception as e:
        logger.error(f"Failed to save config: {e}")
        raise HTTPException(status_code=500, detail=f"保存配置失败：{str(e)}")

# --- Family Member APIs ---
class FamilyMemberRequest(BaseModel):
    name: str
    gender: str = ""
    age: int = 0
    height: float = 0
    avatar_color: str = ""
    relationship: str = ""

class FamilyMemberResponse(BaseModel):
    id: int
    user_id: int
    name: str
    gender: str
    age: int
    height: float
    avatar_color: str
    relationship: str
    sort_order: int
    is_active: bool
    created_at: int
    updated_at: int

@app.get("/api/family-members", response_model=List[FamilyMemberResponse])
async def get_family_members(current_user: User = Depends(get_current_user), session: Session = Depends(get_session)):
    """Get all family members for current user"""
    try:
        uid = current_user.id
        stmt = select(FamilyMember).where(
            FamilyMember.user_id == uid,
            FamilyMember.is_active == True
        ).order_by(FamilyMember.sort_order, FamilyMember.created_at)
        members = session.exec(stmt).all()
        return members
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取家庭成员失败：{str(e)}")

@app.post("/api/family-members", response_model=FamilyMemberResponse)
async def add_family_member(request: FamilyMemberRequest, current_user: User = Depends(get_current_user), session: Session = Depends(get_session)):
    """Add a new family member for current user"""
    try:
        uid = current_user.id

        # Get max sort_order
        stmt = select(FamilyMember.sort_order).where(
            FamilyMember.user_id == uid
        ).order_by(FamilyMember.sort_order.desc()).limit(1)
        result = session.exec(stmt).first()
        max_sort = result if result is not None else 0

        member = FamilyMember(
            user_id=uid,
            name=request.name,
            gender=request.gender,
            age=request.age,
            height=request.height,
            avatar_color=request.avatar_color,
            relationship=request.relationship,
            sort_order=max_sort + 1
        )
        session.add(member)
        session.commit()
        session.refresh(member)

        logger.info(f"Added family member {request.name} for user {uid}")
        return member
    except ValueError:
        raise HTTPException(status_code=400, detail="无效的user_id")
    except Exception as e:
        session.rollback()
        raise HTTPException(status_code=500, detail=f"添加家庭成员失败：{str(e)}")

@app.put("/api/family-members/{member_id}", response_model=FamilyMemberResponse)
async def update_family_member(member_id: int, request: FamilyMemberRequest, current_user: User = Depends(get_current_user), session: Session = Depends(get_session)):
    """Update a family member (own only)"""
    try:
        uid = current_user.id
        member = session.get(FamilyMember, member_id)

        if not member:
            raise HTTPException(status_code=404, detail="家庭成员不存在")

        if member.user_id != uid:
            raise HTTPException(status_code=403, detail="无权操作此家庭成员")

        member.name = request.name
        member.gender = request.gender
        member.age = request.age
        member.height = request.height
        member.avatar_color = request.avatar_color
        member.relationship = request.relationship
        member.updated_at = int(time.time() * 1000)

        session.add(member)
        session.commit()
        session.refresh(member)

        logger.info(f"Updated family member {member_id} for user {uid}")
        return member
    except HTTPException:
        raise
    except ValueError:
        raise HTTPException(status_code=400, detail="无效的user_id")
    except Exception as e:
        session.rollback()
        raise HTTPException(status_code=500, detail=f"更新家庭成员失败：{str(e)}")

@app.delete("/api/family-members/{member_id}")
async def delete_family_member(member_id: int, current_user: User = Depends(get_current_user), session: Session = Depends(get_session)):
    """Delete (deactivate) a family member (own only)"""
    try:
        uid = current_user.id
        member = session.get(FamilyMember, member_id)

        if not member:
            raise HTTPException(status_code=404, detail="家庭成员不存在")

        if member.user_id != uid:
            raise HTTPException(status_code=403, detail="无权操作此家庭成员")

        # Soft delete: set is_active to False
        member.is_active = False
        member.updated_at = int(time.time() * 1000)

        session.add(member)
        session.commit()

        logger.info(f"Deleted family member {member_id} for user {uid}")
        return {"status": "success", "message": "删除成功"}
    except HTTPException:
        raise
    except ValueError:
        raise HTTPException(status_code=400, detail="无效的user_id")
    except Exception as e:
        session.rollback()
        raise HTTPException(status_code=500, detail=f"删除家庭成员失败：{str(e)}")

@app.get("/api/family-members/{member_id}/history")
async def get_member_history(member_id: int, current_user: User = Depends(get_current_user), limit: int = 30, session: Session = Depends(get_session)):
    """Get weight history for a family member (own only)"""
    try:
        uid = current_user.id

        # Verify member belongs to user
        member = session.get(FamilyMember, member_id)
        if not member or member.user_id != uid:
            raise HTTPException(status_code=403, detail="无权访问此成员数据")

        # Query weight records
        stmt = select(WeightRecord).where(
            WeightRecord.member_id == member_id
        ).order_by(WeightRecord.timestamp.desc()).limit(limit)
        records = session.exec(stmt).all()

        history = []
        for record in records:
            history.append({
                "id": record.id,
                "weight": record.weight,
                "bmi": record.bmi,
                "body_fat": record.body_fat,
                "water": record.water,
                "muscle_mass": record.muscle,
                "protein": record.protein if hasattr(record, 'protein') else None,
                "bmr": record.bmr,
                "bone_mass": record.bone_mass,
                "visceral_fat": record.visceral_fat,
                "timestamp": record.timestamp,
                "created_at": record.created_at
            })

        return history
    except HTTPException:
        raise
    except ValueError:
        raise HTTPException(status_code=400, detail="无效的user_id")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取历史记录失败：{str(e)}")

# --- Scale Measurement APIs (小程序专用) ---
class ScaleMeasurementRequest(BaseModel):
    member_id: int
    weight: float
    impedance: int = 0
    bmi: Optional[float] = None
    body_fat: Optional[float] = None
    water: Optional[float] = None
    muscle_mass: Optional[float] = None
    protein: Optional[float] = None
    bmr: Optional[float] = None
    visceral_fat: Optional[float] = None
    bone_mass: Optional[float] = None  # 添加骨量字段

@app.post("/api/scale/measurements")
async def create_scale_measurement(request: ScaleMeasurementRequest, current_user: User = Depends(get_current_user), session: Session = Depends(get_session)):
    """Create a new scale measurement record with time-slot deduplication"""
    try:
        uid = current_user.id
        # Verify member exists, is active, and belongs to current user
        member = session.get(FamilyMember, request.member_id)
        if not member or not member.is_active:
            raise HTTPException(status_code=404, detail="家庭成员不存在或已禁用")
        if member.user_id != uid:
            raise HTTPException(status_code=403, detail="无权为此成员添加数据")

        # 计算当前时段（早中晚夜宵）
        now = datetime.now()
        hour = now.hour
        today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        today_end = now.replace(hour=23, minute=59, second=59, microsecond=999999)

        # 时段定义
        if 5 <= hour < 10:
            meal_period = 'breakfast'  # 早餐前
        elif 10 <= hour < 14:
            meal_period = 'lunch'      # 午餐前
        elif 14 <= hour < 18:
            meal_period = 'dinner'     # 晚餐前
        else:
            meal_period = 'supper'     # 夜宵/睡前

        # 查询该成员今日该时段是否已有记录
        period_start_ts = int(today_start.timestamp() * 1000)
        period_end_ts = int(today_end.timestamp() * 1000)

        existing_stmt = select(WeightRecord).where(
            WeightRecord.member_id == request.member_id,
            WeightRecord.timestamp >= period_start_ts,
            WeightRecord.timestamp <= period_end_ts
        ).order_by(WeightRecord.timestamp.desc())

        existing_records = session.exec(existing_stmt).all()

        # 查找同一时段的记录
        same_period_record = None
        for record in existing_records:
            record_time = datetime.fromtimestamp(record.timestamp / 1000)
            record_hour = record_time.hour

            if 5 <= record_hour < 10 and meal_period == 'breakfast':
                same_period_record = record
                break
            elif 10 <= record_hour < 14 and meal_period == 'lunch':
                same_period_record = record
                break
            elif 14 <= record_hour < 18 and meal_period == 'dinner':
                same_period_record = record
                break
            elif (record_hour >= 18 or record_hour < 5) and meal_period == 'supper':
                same_period_record = record
                break

        if same_period_record:
            # 覆盖更新同一时段的记录
            same_period_record.weight = request.weight
            same_period_record.impedance = request.impedance
            same_period_record.bmi = request.bmi
            same_period_record.body_fat = request.body_fat
            same_period_record.water = request.water
            same_period_record.muscle = request.muscle_mass
            same_period_record.protein = request.protein
            same_period_record.bmr = request.bmr
            same_period_record.bone_mass = request.bone_mass
            same_period_record.visceral_fat = request.visceral_fat
            same_period_record.timestamp = int(time.time() * 1000)

            session.add(same_period_record)
            session.commit()
            session.refresh(same_period_record)

            logger.info(f"Updated {meal_period} measurement for member {request.member_id}: {request.weight}kg")

            record = same_period_record
            message = "更新成功"
        else:
            # 创建新记录
            record = WeightRecord(
                user_id=member.user_id,
                member_id=request.member_id,
                weight=request.weight,
                impedance=request.impedance,
                bmi=request.bmi,
                body_fat=request.body_fat,
                water=request.water,
                muscle=request.muscle_mass,
                protein=request.protein,
                bmr=request.bmr,
                bone_mass=request.bone_mass,
                visceral_fat=request.visceral_fat,
                timestamp=int(time.time() * 1000),
                created_at=int(time.time() * 1000)
            )

            session.add(record)
            session.commit()
            session.refresh(record)

            logger.info(f"Created {meal_period} measurement for member {request.member_id}: {request.weight}kg")
            message = "保存成功"

        # 【修复】保存测量数据后立即失效首页 scale_stats Redis 缓存
        # 避免首页 Dashboard 返回过期的 today_count=0 缓存
        from backend.app.utils.redis_cache import redis_cache
        scale_cache_key = f"scale_stats:user_{member.user_id}"
        await redis_cache.delete(scale_cache_key)
        logger.info(f"[InvalidateCache] 已清除用户 {member.user_id} 的 scale_stats 缓存")

        return {
            "code": 200,
            "message": message,
            "data": {
                "id": record.id,
                "weight": record.weight,
                "timestamp": record.timestamp,
                "meal_period": meal_period
            }
        }
    except HTTPException:
        raise
    except Exception as e:
        session.rollback()
        logger.error(f"Failed to create scale measurement: {e}")
        raise HTTPException(status_code=500, detail=f"保存失败：{str(e)}")

@app.get("/api/scale/members")
async def get_scale_members(current_user: User = Depends(get_current_user), session: Session = Depends(get_session)):
    """Get all active family members for current user (scale page)"""
    try:
        user_id = current_user.id

        stmt = select(FamilyMember).where(
            FamilyMember.user_id == user_id,
            FamilyMember.is_active == True
        ).order_by(FamilyMember.sort_order, FamilyMember.created_at)
        members = session.exec(stmt).all()

        result = []
        for member in members:
            # Get latest weight for this member
            weight_stmt = select(WeightRecord).where(
                WeightRecord.member_id == member.id
            ).order_by(WeightRecord.timestamp.desc()).limit(1)
            latest_record = session.exec(weight_stmt).first()

            # Get weight history count
            history_stmt = select(WeightRecord).where(
                WeightRecord.member_id == member.id
            )
            history_count = len(session.exec(history_stmt).all())

            result.append({
                "id": member.id,
                "name": member.name,
                "gender": member.gender,
                "age": member.age,
                "height": member.height,
                "avatar_color": member.avatar_color,
                "relationship": member.relationship,
                "last_weight": latest_record.weight if latest_record else None,
                "sort_order": member.sort_order
            })

        return {"code": 200, "data": result}
    except Exception as e:
        logger.error(f"Failed to get scale members: {e}")
        raise HTTPException(status_code=500, detail=f"获取成员列表失败：{str(e)}")

@app.put("/api/scale/members/{member_id}")
async def update_scale_member(member_id: int, request: FamilyMemberRequest, current_user: User = Depends(get_current_user), session: Session = Depends(get_session)):
    """Update a family member (own only, alias for PUT /api/family-members/{member_id})"""
    try:
        uid = current_user.id
        member = session.get(FamilyMember, member_id)
        if not member:
            raise HTTPException(status_code=404, detail="家庭成员不存在")
        if member.user_id != uid:
            raise HTTPException(status_code=403, detail="无权操作此家庭成员")

        member.name = request.name
        member.gender = request.gender
        member.age = request.age
        member.height = request.height
        member.avatar_color = request.avatar_color
        member.relationship = request.relationship
        member.updated_at = int(time.time() * 1000)

        session.add(member)
        session.commit()
        session.refresh(member)

        return {"code": 200, "message": "修改成功", "data": {"id": member.id}}
    except HTTPException:
        raise
    except Exception as e:
        session.rollback()
        logger.error(f"Failed to update member: {e}")
        raise HTTPException(status_code=500, detail=f"修改失败：{str(e)}")


# ---------------------------------------------------------------------------
# 手机号注册状态查询 API
# ---------------------------------------------------------------------------

@app.get("/api/auth/check-phone")
async def check_phone_exists(phone: str, session: Session = Depends(get_session)):
    """查询手机号是否已注册"""
    if not phone or len(phone) != 11:
        raise HTTPException(status_code=400, detail="请输入正确的11位手机号")
    user = session.exec(select(User).where(User.phone_number == phone)).first()
    return {"exists": user is not None}


# ---------------------------------------------------------------------------
# 账号管理与隐私合规 API
# ---------------------------------------------------------------------------

class ChangePasswordRequest(BaseModel):
    password: str

@app.post("/api/auth/change-password")
async def change_password(
    request: ChangePasswordRequest,
    current_user: User = Depends(get_current_user),
    session: Session = Depends(get_session)
):
    """修改当前登录用户的密码"""
    try:
        new_password = request.password.strip()
        if not new_password or len(new_password) < 4:
            raise HTTPException(status_code=400, detail="密码长度不能少于4位")

        current_user.password_hash = hash_password(new_password)
        current_user.updated_at = int(time.time() * 1000)
        session.add(current_user)
        session.commit()

        logger.info(f"密码修改成功: user_id={current_user.id}")
        return {"status": "success", "message": "密码修改成功"}
    except HTTPException:
        raise
    except Exception as e:
        session.rollback()
        raise HTTPException(status_code=500, detail=f"修改密码失败：{str(e)}")


class DeleteAccountRequest(BaseModel):
    pass

@app.post("/api/auth/delete-account")
async def delete_account(
    request: DeleteAccountRequest,
    current_user: User = Depends(get_current_user),
    session: Session = Depends(get_session)
):
    """注销当前登录用户的账号：删除用户及所有相关数据"""
    try:
        user_id = current_user.id
        user = current_user

        logger.warning(f"开始注销账号: user_id={user_id}, phone={user.phone_number}")

        # 1. 删除所有体重记录
        weight_stmt = select(WeightRecord).where(WeightRecord.user_id == user_id)
        weight_records = session.exec(weight_stmt).all()
        for record in weight_records:
            session.delete(record)
        logger.info(f"已删除 {len(weight_records)} 条体重记录")

        # 2. 删除所有家庭成员
        member_stmt = select(FamilyMember).where(FamilyMember.user_id == user_id)
        members = session.exec(member_stmt).all()
        for member in members:
            session.delete(member)
        logger.info(f"已删除 {len(members)} 个家庭成员")

        # 3. 删除所有设备配置
        config_stmt = select(SystemConfig).where(SystemConfig.user_id == user_id)
        configs = session.exec(config_stmt).all()
        for cfg in configs:
            session.delete(cfg)
        logger.info(f"已删除 {len(configs)} 条配置")

        # 4. 删除分享记录（作为分享者和被分享者）
        from backend.app.models.models import DeviceShare, SharedDeviceConfig
        share_stmt = select(DeviceShare).where(
            (DeviceShare.from_user_id == user_id) | (DeviceShare.to_user_id == user_id)
        )
        shares = session.exec(share_stmt).all()
        for share in shares:
            # 删除分享的配置映射
            sub_stmt = select(SharedDeviceConfig).where(SharedDeviceConfig.share_id == share.id)
            sub_configs = session.exec(sub_stmt).all()
            for sc in sub_configs:
                session.delete(sc)
            session.delete(share)
        logger.info(f"已删除 {len(shares)} 条分享记录")

        # 5. 删除用户本身
        session.delete(user)
        session.commit()

        logger.warning(f"账号已完全注销: user_id={user_id}")
        return {
            "status": "success",
            "message": "账号已成功注销，所有数据已永久删除",
        }
    except HTTPException:
        raise
    except Exception as e:
        session.rollback()
        logger.error(f"注销失败: {e}")
        import traceback
        logger.error(traceback.format_exc())
        raise HTTPException(status_code=500, detail=f"注销失败：{str(e)}")


# --- Cache Monitoring APIs ---
@app.get("/api/cache/stats")
async def get_simple_cache_stats(session: Session = Depends(get_session)):
    """获取缓存统计信息

    返回缓存命中率、未命中率、总请求数等统计信息
    """
    stats = redis_cache.get_stats()
    return {
        "status": "success",
        "data": stats
    }


@app.post("/api/cache/reset")
async def reset_cache_stats(session: Session = Depends(get_session)):
    """重置缓存统计信息

    清除所有缓存统计计数器
    """
    redis_cache.reset_stats()
    return {
        "status": "success",
        "message": "缓存统计已重置"
    }

