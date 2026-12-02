# `/api/auth/bind` 500 错误：三层根因完整排查链

> 归档合并自（2026-12-02）：`overview-auth-bind-500.md`（初次排查：微信凭证缺失 + 异常兜底）、`overview-auth-bind-redis.md`（二次排查：Redis 宕机）、`overview-deploy-seed.md`（根因级修复：部署流程缺 seed）。
> 三份文档是同一问题由浅入深的三层根因，合并为一条完整证据链。均为**已修复的历史记录**。

## 结论速览（三层根因递进）

| 层级 | 表象/根因 | 修复 | 文档来源 |
|---|---|---|---|
| L1 | `WECHAT_APPID`/`WECHAT_SECRET` 未配置 → 预检抛 500（10ms 极快返回） | 配置凭证 + 异常兜底改 502 | auth-bind-500 |
| L2 | 凭证在 DB 正确，但 Redis 宕机 → 配置读取链在 Redis 层恒失败 → 误报 500 | 进程内缓存兜底（三级读取） | auth-bind-redis |
| L3（根因级） | 部署流程从不执行 `schema_mysql.sql` 的全局配置 INSERT → `systemconfig` 空表 | `init_db()` 内幂等 seed | deploy-seed |

---

## L1 · 初次排查：微信凭证缺失

**现象**：本地 `POST /api/auth/bind`（经 `login.js → _doBindLogin → api.auth.bind → cloud_request.js`，自动重试 2 次），三次均 **500**，耗时 **10ms / 11ms / 15ms**。

**根因**：`WECHAT_APPID`/`WECHAT_SECRET` 未配置，微信凭证预检在 handler 最开头抛 `HTTPException(500)`。

```
auth_bind_login (main.py:1860)
  └─ wx_code2session(code)  (main.py:1876 → 814)
       └─ _ensure_global_config("WECHAT_APPID")  (main.py:816 → 796)
            └─ 缓存(redis) 缺失 → DB(systemconfig, user_id=0) → env
               └─ 三者皆无 → raise HTTPException(500, "系统配置 WECHAT_APPID 缺失…")  (main.py:807)
```

**为什么 ~10ms**：预检只做 Redis/DB 查找，发生在任何对 `api.weixin.qq.com` 的 HTTPS 外网调用（≥100ms）之前。10ms 证明失败在网络调用之前 —— 正是配置预检。

**已排除**：Redis 不可用时 `redis_cache.get` 返回 None 不抛异常（不会 500）；`User` 表含 handler 写入全部列，无缺列。

**修复 2（代码健壮性）**：`wx_code2session` 原仅捕获 `(httpx.ConnectError, ssl.SSLError)`，本地无外网时 `ConnectTimeout/ReadTimeout/RemoteProtocolError` 或非 JSON 响应会泄漏 500。改为捕获 `(httpx.HTTPError, ssl.SSLError, ValueError)`，统一抛 `HTTPException(502, "微信服务请求失败…")`。即本地不可达微信时返回 502 而非 500。

---

## L2 · 二次排查：Redis 宕机导致误报

**现象**：填写凭证后仍报「WECHAT_APPID 缺失」。核查发现 `auto_home.systemconfig` 表中 `WECHAT_APPID` 已存在且值正确（`wxa5e716fb0093a6c1`, active=1）；`.env` 无需设置（DB 为权威源，符合设计）。**真正根因：Redis 宕机**（直连 `127.0.0.1:6379` 报 `ConnectionError 10061`）。

**检查逻辑**（用户关注点）：`/api/auth/bind → wx_code2session → _ensure_global_config("WECHAT_APPID")`，**会查库并缓存**：
1. **启动时（lifespan）**：`init_db()` → `seed_global_configs()` 写凭证入表（幂等）；`_load_global_configs()` 从 `systemconfig(user_id=0)` 读 → 回退 env → 合并写 Redis 键 `global_configs`（TTL 24h）。
2. **请求时**：`_ensure_global_config` 先读 Redis（命中即返回，不查库）；取不到才回退 `_load_global_configs()` 重查 DB，仍取不到才抛 500。
3. 加解密：`get_config_from_db` 查 `is_active=1` 且 `user_id=0` 的最新行；`is_encrypted` 为真时自动解密。

**为什么 DB 有值却 500**：Redis 未连接时 `redis_cache.get` 返回空字典 → 回退 `_load_global_configs()` 确实从 DB 查到正确值，但随后 `redis_cache.set` 是 **no-op**（未连接直接 return），缓存没写进去 → 回到 `_ensure_global_config` 再读 Redis 仍空 → 抛 500。即：**DB 配置完全正确，但 Redis 一宕机整条配置读取链就在 Redis 层恒失败**，错误信息还误导去查 systemconfig/env。

**修复**：`main.py` 新增进程内两级缓存 `_GLOBAL_CONFIG_CACHE`/`_GLOBAL_CONFIG_CACHE_TIME`（5 分钟 TTL）作 Redis 兜底：
- `_load_global_configs()` 写 Redis 的同时写进程内缓存；
- `_ensure_global_config()` 改为 **进程内 → Redis → 重加载(DB)** 三级读取，Redis 不可用也能从 DB 直读并填充进程内缓存，仅 DB + env 都缺失时才 500。

`py_compile main.py` 通过。用户侧仍需：启动 Redis（否则 device_cache/token 缓存仍受限，但配置类接口已不依赖）、重启后端加载新代码。

**备忘**：应用实际连库名 `auto_home`（`db.py:30` 写死，旧项目名），非 `nichespirit`；沙箱可直连 MySQL(46399) 但 Redis(6379) 被拒。

---

## L3 · 根因级修复：部署流程缺全局配置 seed

**根因**：部署步骤 = `uv sync` → `uv run uvicorn backend.app.main:app`。`init_db()`（`backend/app/models/db.py`）**只调 `create_all` 建表，从不执行 `schema_mysql.sql` 里的全局配置 INSERT**。启动序列：`init_db()`（空表）→ `_load_global_configs()`（读 systemconfig，空！）→ 回退 env → 缺凭证 → bind 500。`schema_mysql.sql:136-142` 明明初始化了 5 条全局配置，但部署流程从头到尾没执行它。

**修复**：
1. **抽出幂等 seed 脚本 `database/seed_config.sql`**（新建）：仅保留 `INSERT ... ON DUPLICATE KEY UPDATE`（5 条全局配置），无 DROP/CREATE，可重复执行。`schema_mysql.sql` 保留为首次全量建库脚本（顶部注释含 DROP、勿重复执行）。
2. **`init_db()` 内执行 seed**（`db.py`）：新增 `seed_global_configs()`，基于 `__file__` 向上 3 级定位 `database/seed_config.sql`（**不依赖 cwd**，兼容 Vercel/不同启动目录），`engine.begin()` 执行，异常仅 warn 不中断启动。`init_db()` 末尾调用 —— 保证「建表 → seed → 加载配置」严格顺序。
3. **启动顺序自检**：`main.py:122 init_db()`（内部 `db.py:89 seed_global_configs()`）→ `main.py:126 _load_global_configs()`。`_load_global_configs` 回退链 DB 优先于 env，seed 进 DB 的真实凭证压过 `.env` 兜底。
4. **文档/配置清理**：`schema_mysql.sql` 顶部加角色注释；README 步骤 3 补全「首次建库跑 schema_mysql.sql 一次；日常部署自动 seed，无需手动跑 SQL；配置优先级 systemconfig 表 > .env」；清理 `.env` 中 `WECHAT_*` 占位符（DB seed 为权威源）。

**验证**：`py_compile db.py` OK；启动顺序核对 seed 在 `_load_global_configs()` 之前；grep 确认 `seed_global_configs` 在 `init_db` 内被调用。

---

## 请求契约与错误码（L1 核对，仍适用）

**请求**（`api.auth.bind({account, password, code})` → `POST /api/auth/bind`）：`account` 11 位手机号必填、`password` 明文 ≥4 位必填、`code` 为 `wx.login()` 临时 code 必填、`force_bind`/`skip_bind` 可选。

**成功响应（200）**：`{token, user_id, phone_number, openid, nickname, is_new_user, openid_bound}`。

| 状态码 | 含义 | 前端行为（`_doBindLogin`, login.js:390+） |
|---|---|---|
| 400 | 参数错误 / 微信 errcode≠0 | 通用错误提示 |
| 401 | 手机号或密码错误 | 密码错误提示 |
| 409 | `DEVICE_BOUND` openid 已绑其它账号 | 弹窗询问 `force_bind`/`skip_bind` |
| 502 | 微信服务不可达（L1 修复后） | 通用错误提示（明确微信不可达） |
| 500 | 配置缺失（修复后仅极个别未覆盖路径） | 通用"网络错误"提示 |

`cloud_request.js` 对 5xx/网络失败自动重试 2 次 —— 即日志中 3 次尝试（10/11/15ms）。

---

## 遗留 / 安全提示

- `systemconfig.idx_user_key` 是**普通索引非 UNIQUE**，`ON DUPLICATE KEY UPDATE` 实际**不去重**：重复跑 seed 会插入值相同多行（因 `get_config_from_db` 取 `id.desc().first()`，功能无碍，但累积脏行）。严格去重需将 `(user_id, key)` 改 UNIQUE 索引（**注意：本项目当前约束禁止改表结构，此项仅记录不改**）。
- `WECHAT_SECRET` 明文写在 `seed_config.sql`/`schema_mysql.sql` 并提交仓库内。生产建议：改为环境变量/密钥管理器注入，seed 仅占位、部署时由 CI 注入真实值。
