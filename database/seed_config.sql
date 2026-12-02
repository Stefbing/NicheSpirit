-- ============================================================
-- NicheSpirit 全局配置 Seed（幂等，可重复执行）
-- ============================================================
-- 说明：
--   本文件只包含全局配置（user_id=0）的初始化数据，不含任何 DROP/CREATE。
--   由后端 backend/app/models/db.py 的 seed_global_configs() 在每次启动时自动执行，
--   确保全局配置（微信 AppID/Secret、Token 有效期等）始终存在于 systemconfig 表，
--   避免依赖手动执行或环境变量，消除"部署后配置缺失导致 500"的问题。
--
--   schema_mysql.sql 是【完整建库脚本】（DROP + CREATE + 本段 seed），仅用于首次手动初始化全新数据库。
--   日常部署/重启只需依赖本文件（应用启动自动加载），无需再手动跑 SQL。
--
--   幂等性：使用 INSERT ... ON DUPLICATE KEY UPDATE，重复执行不会报错
--   （注：systemconfig.idx_user_key 为普通索引而非 UNIQUE，重复执行会插入相同值的多行，
--    但 get_config_from_db 取 id.desc().first()，功能不受影响；如需严格去重可后续改为 UNIQUE 索引）。
-- ============================================================

INSERT INTO `systemconfig` (`user_id`, `key`, `value`, `is_encrypted`, `is_active`, `updated_at`)
VALUES (0, 'app_version', '0.7.0', 0, 1, UNIX_TIMESTAMP() * 1000),
       (0, 'PETKIT_DISABLE_SSL_VERIFY', 'false', 0, 1, UNIX_TIMESTAMP() * 1000),
       (0, 'WECHAT_APPID', 'wxa5e716fb0093a6c1', 0, 1, UNIX_TIMESTAMP() * 1000),
       (0, 'WECHAT_SECRET', '879cf5cf628f1dd9ea5cc2ed8fac672b', 0, 1, UNIX_TIMESTAMP() * 1000),
       (0, 'TOKEN_EXPIRE_HOURS', '720', 0, 1, UNIX_TIMESTAMP() * 1000)
ON DUPLICATE KEY UPDATE `value` = VALUES (`value`);
