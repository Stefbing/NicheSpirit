"""
缓存Key命名规范 - 统一缓存Key生成规则

命名规则（2026-12-02 统一为实际写入格式，消除冒号/下划线双格式错位）：
1. 用户相关：user_{user_id}_{data_type}      （写入/读取/失效/预热统一格式）
2. PetKit统计：user_{user_id}_petkit_stats_{device_id}
3. 共享凭据：user_{user_id}_shared_creds
4. Dashboard：dashboard:user_{user_id}
5. 平台首用户：platform:{platform}:first_user

【重要】本模块是缓存 key 的唯一真源。写入、读取、失效、预热一律调用
对应 build_* 函数，禁止在业务代码里硬编码 f-string 拼 key。
"""


def build_user_cache_key(user_id: int, data_type: str) -> str:
    """
    构建用户缓存Key
    Args:
        user_id: 用户ID
        data_type: 数据类型（如：petkit_devices、cloudpets_servings、shared_creds等）
    Returns:
        缓存Key字符串（下划线格式，对齐 dashboard/data_sync 的实际写入）
    """
    return f"user_{user_id}_{data_type}"


def build_session_cache_key(platform: str, user_id: int) -> str:
    """
    构建会话缓存Key
    Args:
        platform: 设备平台（petkit/cloudpets）
        user_id: 用户ID
    Returns:
        缓存Key字符串
    """
    return f"session:{platform}:user_{user_id}"


def build_dashboard_cache_key(user_id: int) -> str:
    """
    构建Dashboard缓存Key
    Args:
        user_id: 用户ID
    Returns:
        缓存Key字符串
    """
    return f"dashboard:user_{user_id}"


def build_petkit_stats_cache_key(user_id: int, device_id: str) -> str:
    """
    构建PetKit设备统计缓存Key（基于设备ID）
    Args:
        user_id: 用户ID
        device_id: PetKit设备ID
    Returns:
        缓存Key字符串
    """
    return f"user_{user_id}_petkit_stats_{device_id}"


def build_shared_creds_cache_key(user_id: int) -> str:
    """
    构建共享凭据缓存Key
    Args:
        user_id: 用户ID
    Returns:
        缓存Key字符串
    """
    return f"user_{user_id}_shared_creds"


def build_platform_first_user_cache_key(platform: str) -> str:
    """
    构建平台首个用户缓存Key
    Args:
        platform: 设备平台（petkit/cloudpets/xiaomi）
    Returns:
        缓存Key字符串
    """
    return f"platform:{platform}:first_user"
