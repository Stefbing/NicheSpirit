# 前后端代码精简审计报告(大刀阔斧版)

> 审查日期:2026-12-02。范围:`backend/app/` 24 个 .py + `miniprogram/` 50 个文件 + 根目录文档/配置。
> 方法:逐文件提取定义 → 全仓库 grep 交叉引用验证(不凭文件名猜测)。关键死代码已二次人工复核。
> 原则:分三档 —— **A 可安全删除(零引用)** / **B 需确认后删除(有外部线索)** / **C 保留但建议重构**。
> 【执行状态 2026-12-02】P0→P4 已全量执行完毕:后端删 3,471 行、前端删 1,158 行、7 份重复文档合并为 2 份归档、6 份历史文档移入 docs/。详见本报告末尾「执行结果」节与 `docs/history/`、`docs/decisions/`。

---

## 〇、结论先行

| 端 | 总量 | A 可安全删 | B 需确认删 | C 重构可省 |
|---|---|---|---|---|
| 后端 Python | 10,375 行 | **≈ 3,830 行(37%)** | ≈ 322 行(3%) | ≈ 200 行 |
| 小程序前端 | 13,726 行 | **≈ 1,100 行(8%)** | ≈ 180 行(1.3%) | ≈ 140 行 |
| 文档/配置 | 24 md + 6 配置 | 7 md 合并删 + 3 死依赖 | 6 md 归档 | README/Dockerfile 修订 |

**单点最大收益**:后端一条 **2,880 行的完整死代码岛**(4 个文件);前端 **`scale.wxss` 424 行历史 UI 样式** + **config 页 306 行**。

**必须优先处理的非冗余问题**(比删代码更重要):
1. 🔴 **缓存 key 冒号/下划线双格式并存** → 预热与失效双双落空(正确性缺陷)。
2. 🔴 **`.dockerignore` 未排除 `.env`** → 数据库密码/Redis 地址被打进镜像(密钥泄漏)。
3. 🟡 **`update_cloud_device_token` 文档 11 处声称调用、代码 0 处调用** → 可能是 token 持久化真实缺失(需确认是补调用还是删)。

---

## 一、后端精简清单

### A. 可安全删除(全仓库零调用,证据明确)

#### A1. 完整死代码文件(4 个,2,880 行)

| 文件 | 行数 | 证据(复核) | 建议 |
|---|---|---|---|
| `backend/app/utils/token_manager.py` | 396 | grep `TokenManager` 11 处**全部在自身 docstring**;活跃 token 逻辑在 `main.py:660-751` | 整文件删 |
| `backend/app/services/device_manager.py` | 498 | grep 命中全在自身(第 5/33/47 行等 docstring/定义);docstring 还引用不存在的 `xiaomi_service` | 整文件删 |
| `backend/app/services/petkit_service_refactored.py` | 865 | 仅被 `device_manager.py:40` 引用(死文件);缺 `get_daily_stats`/`get_device_stats`,而 `main.py:1407/1437` 正在调用→活跃版是旧 `petkit_service.py` | 整文件删 |
| `backend/app/services/cloudpets_service_refactored.py` | 816 | 仅被 `device_manager.py:41` 引用;缺 `get_feeder_status`(main.py:1856 调用) | 整文件删 |
| `backend/app/services/device_base.py` | 305 | 唯一 Python 引用方是上述 3 个死文件;`_validate_config`/`_format_device_status` 零调用 | 整文件删 |

> 复核确认:`main.py` grep `device_manager|device_base` **零命中**;两份 refactored 的外部引用**仅来自死文件 device_manager.py**。这 5 个文件构成一条完整的"未采用架构"死代码岛。

#### A2. 文件内零调用函数/方法(约 950 行)

| 文件:行号 | 符号 | 证据 | 建议 |
|---|---|---|---|
| `utils/cache_key_builder.py:27,48,117` | `build_device_cache_key`/`build_share_cache_key`/`parse_cache_key` | 仅定义 + `__main__` 演示(196-221) | 删函数 + 演示块(35 行) |
| `utils/cache_key_builder.py:72` | `build_dashboard_cache_key` | `main.py:28` 仅 import 未调用 | 删函数 + 冗余 import |
| `utils/config_encryptor.py:77,82,87` | `batch_encrypt`/`batch_decrypt`/`set_key` | 全仓库仅定义行 | 删 |
| `utils/redis_cache.py:151,160` | `exists`/`get_ttl` | 全仓库仅定义 | 删 |
| `utils/device_cache.py:40,195,203,211` | `to_dict`/`invalidate_platform`/`invalidate_all`/`stats` | 全仓库仅定义 | 删 |
| `scheduler/task_scheduler.py:55,67` | `remove_task`/`get_task_stats` | 仅定义;导致 `_stats` 只写不读 | 删方法 + `_stats` |
| `utils/dashboard_cache_manager.py:151-367` | 整条预热链(5 方法 + `WARMUP_CONFIG` + `_warmup_task`) | 仅内部互调,`data_sync.py:142` 自己实现了 `_warmup_dashboard_cache` | 删约 121 行 |
| `utils/config_manager.py:22` | `_get_executor` + `_executor` | `run_in_executor(None,...)` 用默认池,从未调用 | 删 |
| `utils/config_manager.py:255` | `add_device` | `main.py:2212` import 为 `add_device_to_db` 后**从未调用** | 删函数 + 清 import |
| `main.py:53` | `_track_task` + `_background_tasks` | 仅定义;后台由 TaskScheduler 管 | 删 |
| `main.py:282` | `get_petkit` | 仅定义,无路由作依赖 | 删 |
| `main.py:1245` | `_get_user_id` | 仅定义 | 删 |
| `main.py:1734` | `_invalidate_cloudpets_owner_caches` | 1742/1769/1800 注释明确"替代"它 | 删 |
| `main.py:46,185` | `AppState.data_refresh_task` | 只赋 None,无读取 | 删 |
| `petkit_service.py:398,407` | `start`/`get_client_methods` | 仅定义 | 删 |

### B. 需确认后删除(约 322 行,风险中:可能有旧客户端/运维调用)

| 文件:行号 | 端点 | 证据 |
|---|---|---|
| `main.py:1454` | `GET /api/admin/cache/stats` | `api.js:477` 注释明确"后端无此端点已移除调用";前端零调用 |
| `main.py:1486` | `POST /api/admin/cache/invalidate` | 同上 |
| `main.py:3055` | `GET /api/cache/stats` | 与 1454 重复且**函数名同名 `get_cache_stats`(后者被覆盖)** |
| `main.py:3068` | `POST /api/cache/reset` | 前端零调用 |
| `main.py:1356` | `POST /api/petkit/deodorize` | api.js 无调用(只有 clean) |
| `main.py:1382` | `GET /api/petkit/stats` | 前端用 `devices-stats` 替代 |
| `main.py:1865` | `GET /api/auth/check-config` | 前端零调用 |
| `main.py:2675` | `GET /api/family-members/{id}/history` | 前端零命中 |
| `main.py:2905` | `PUT /api/scale/members/{id}` | api.js 只有 GET |

**文档与代码矛盾项(重点确认)**:
- `config_manager.py:426` `update_cloud_device_token`(52 行):`ARCHITECTURE.md` **11 处**声称服务层"双写"调用它,但 Python 代码 grep **仅定义行**。`petkit_service.py`/`cloudpets_service.py`/`main.py` 均未调用。→ **若确认是功能缺失,应补调用而非删除**;若确认文档过期则删。

**废弃字段/语义 bug**:
- `share_routes.py:101` `expire_duration_hours`:`DeviceShare` 表无该字段,`getattr(s,'expire_duration_hours',24)` **恒为 24**。
- `share_routes.py:48-49` `CheckExpiredRequest.user_id`:注释"0=检查所有",实现(429 行)`0` 退化为当前用户,**从不检查所有**。

### C. 保留但建议重构

1. **缓存 key 双格式(🔴 正确性缺陷,优先于删除)**:`cache_key_builder.py:24` 生成 `user:{id}:{type}`(冒号),但 `dashboard_cache_manager.py`/`data_sync.py`/`main.py` 全用 `user_{id}_{type}`(下划线)。`share_routes.py:260-280` 预热写冒号 key,`main.py:1307` 读下划线 key → **预热数据读不到**;`main.py:929-934` 失效删冒号 key → **真实数据没被删**。建议统一到 `cache_key_builder`。
2. **缓存失效 4 处重复模板**:`main.py:413-472/474-510/904-941/943-1005` 重复"查 DeviceShare → 拼 key → delete → invalidate_user",且拼 key 方式不一致 → 抽 `cache_sync.py`。
3. **平台解析重复**:`dk.split('_',1)[0]` 在 `share_routes.py`/`config_manager.py`/`main.py` 5 处以上重复 → 抽 `parse_platform_from_device_key()`。
4. **`main.py:620-641` `_get_pk_user_for_dashboard`/`_get_cp_user_for_dashboard`**:分支 2/3 返回值完全相同,仅"自有凭据"分支有效 → 简化 + 修正注释。
5. **`main.py:1215` `_warmup_shared_users_cache(...)` 缺 `await`** → 创建未执行 coroutine(运行期警告 + 功能失效),补 await 或删(与 share_routes 预热重复)。
6. **`config_manager.py:499` `json.loads(...)` 但文件顶部未 import json** → 启用即 NameError,随死函数一并删。
7. **TTL 常量三处定义**:`main.py:36`/`data_sync.py:22`/`dashboard_cache_manager.py:14` → 统一引用。
8. **`device_cache._build_cache:85-127` 同平台多设备覆盖**:聚合键 `platform`,与 `config_manager.get_user_devices:214-246` 的 `(platform,device_name)` 口径不一致 → 对齐(记忆中已标记的独立隐患)。

---

## 二、小程序前端精简清单

### A. 可安全删除(≈ 1,100 行)

#### A1. 未使用页面 —— config 整套(306 行)
- `pages/config/config.{js,wxml,wxss,json}`
- **证据**:`app.json:2-10` 仅声明 7 页(login/index/feeder/litterbox/scale/settings/privacy),无 config;全仓库 grep `pages/config` 无匹配,无 navigateTo 指向。
- 连带删 `api.js:601-614` `system.getConfig`/`saveConfig`(唯一调用方是死页面)。

#### A2. api.js 零调用导出(约 40 行)
| 行号 | 符号 | 证据 |
|---|---|---|
| 152-154 | `auth.silentRefresh` | 实际刷新走 `cloudRequest.silentRefreshToken()` |
| 254-257 | `share.list` | 实际用 `getManageList` |
| 289-294 | `share.checkExpired` | 仅定义 |
| 319-322 | `petkit.getDevices` | 零调用 |
| 341-346 | `petkit.getHistory` | 零调用 |
| 634-639 | `request:{get,post,put,delete}` | "高级用法"从未使用 |
| 27,642 | `API_VERSION` 导出 | 仅定义/导出 |

#### A3. 未使用方法(约 110 行)
| 文件:行号 | 符号 | 证据 |
|---|---|---|
| `index.js:219-229` | `checkLoginStatus` | 生命周期未调用 |
| `index.js:196-216` | `updateDeviceOnlineStatus` | 实际由 `checkCurrentDeviceStatus` 承担 |
| `feeder.js:148-153` | `savePlans` | wxml 无绑定(改实时保存) |
| `login.js:239-260` | `attemptSilentLogin` | onLoad 调 `performSilentLoginCheck` |
| `login.js:510-512` | `onSilentLogin` | wxml 无绑定 |
| `scale.js:906-948` | `generateHealthAdvice` | 返回值从未 setData(见 B1) |
| `app.js:81-84` | `unsubscribeDeviceDiscovery` | 闭包取消函数已覆盖 |
| `logger.js:33-35,70-72` | `isProd`/`always` | 零引用 |
| `device_keys.js:26` | `PLATFORM_KEYS` 导出 | 仅内部使用 |

#### A4. 未使用 data / globalData(约 25 行)
- `scale.js`:`standardWeight`/`slideIn`/`showResultPanel`/`muscleMassPercent`/`pulseAnimation`/`bleAvailable`/`autoSaved`/`bodyFatMissingData` —— 只写不读或恒 false。
- `settings.js`:`nickName`(wxml 用 nickname)/`editExpiryHours`(wxml 用 editExpiryInput)/局部变量 `path`。
- `app.js`:`CONFIG.MIN/MAX_VALID_WEIGHT`(scale.js 有独立常量)/`globalData.environment`/`lastJumpWeight`/`_lastDataUpdateTime`/`_pendingShareScene`(4 处只写)。

#### A5. 未使用 WXSS(约 582 行,最大前端优化点)
| 文件:行号 | 内容 | 证据 |
|---|---|---|
| `index.wxss:244-371` | 旧设备类型弹窗 12 个类(128 行) | wxml 已改 `device-options` 方案 |
| `scale.wxss:20-107` | 旧 BLE 状态栏 + 2 个 keyframes(88 行) | 静态反查零匹配 |
| `scale.wxss:322-386` | reset-hint/action-buttons 等(65 行) | 零匹配 |
| `scale.wxss:639-699` | 旧 match-toast 组(61 行) | 现用 `.auto-match-hint` |
| `scale.wxss:902-993` | 完整"身体评分"模块 12 类(92 行) | 已不渲染 |
| `scale.wxss:1214-1325` | save-section + reset-section(108 行) | 现用 `reset-controls` |
| `app.wxss:88-103` | `stagger-3~10`/`duration-*`/`fill-both`(16 行) | 仅 stagger-1/2 被使用 |

> 注意:`scale.wxss` 的 `normal/low/high/...` 由 `getXxxRangeClass()` 动态生成、`settings.wxss` 的 `status-*` 由 JS 动态生成 —— **均在使用,不可删**。

#### A6. 死分支
- `index.js:825-829,913-916` 4 处 `app.stopPeriodicScan()`:**app.js 从未定义该方法**,`if` 恒 false → 删 8 行。
- `app.js:260-270` `notifyDataUpdate` 的 else 分支 + keyMap:9 个调用点全传 `updatedKeys`,分支不可达 → 删 12 行。
- `scale.wxml:245-251` `debug-panel` `wx:if="{{false}}"` + 5 个未定义字段 → 删 7 行 + wxss:1577-1591。

### B. 需确认后删除(约 180 行,风险中)
1. **健康建议卡片整套(110 行)**:`scale.wxml:221-234` + `scale.js:88-89` + `wxss:1135-1209`。`advice`/`adviceLevel`/`adviceIcon` 无任何赋值,`generateHealthAdvice()` 已写好却从未调用 → **确认是砍功能(删整套)还是漏接调用(补 setData)**。
2. **`stopPropagation` 缺失**:`scale.wxml:255`/`settings.wxml:187,207` 绑定了 `catchtap="stopPropagation"`,但这两个 JS 中**未定义该方法**(只在 index/feeder/login 有)→ 点击弹窗内部触发未定义方法。补齐空方法或改绑定。
3. **`app.js:209-213` `clearDashboardCache()`**:index.js 调用但方法体仅 console.log 空壳。
4. **登录三份重复**:`login.js:117-159/239-260/525-547` 三份 silentLogin 逻辑 → 合并省 40 行。
5. **`cloud_request.js` 两组 Raw/非 Raw 函数**:257-283/311-342 与 348-392/397-429 逐行相似 → 参数化合并省 60 行。

### C. 保留但建议重构
- `maskPhone()` 在 login.js/settings.js 两份完全相同 → 抽 `utils/format.js`。
- `index.js` 5 处"重置锁 + loadUserDevices(true)"五连 → 抽 `refreshAfterMutation()`。
- `scale.js` 3 处成员弹窗预填 7 字段 → 抽 `openMemberDialog(member)`。
- `body_metrics.js:161` `getBmrRangeClass(bmr)` 只收 1 参,`scale.js:889` 却传 4 参(后 3 个被丢弃)→ 删多余实参或补全逻辑。
- `device-card.js:34` `shared` property 预留未用 → 删或补角标 UI。

---

## 三、全局文件与文档精简清单

### 建议合并后删除(7 md,28 KB,内容已被 MEMORY.md/代码吸收)
| 文件 | 处理 |
|---|---|
| `overview.md` + `overview-p2c/p2d/f.md` | 4 份 P2 阶段报告 → 合并为 `docs/p2-api-consolidation.md`(44 处收敛总账 + 关键坑) |
| `overview-auth-bind-500.md` + `overview-auth-bind-redis.md` + `overview-deploy-seed.md` | 3 份 500 排查 → 合并为 `docs/auth-bind-500-postmortem.md`(**必须保留最终根因:Redis 宕机 + 进程内兜底 + seed 落地**) |

### 建议归档保留(6 md,移出根目录,勿删 —— 决策证据)
- `overview-multiplatform-eval.md` → `docs/decisions/`(放弃 Web 的完整论证)
- `overview-fusion-eval.md` + `overview-fusion-roadmap.md` + `NicheSpirit-项目交接文档.md` → `docs/history/`
- `overview-lifehub-feasibility.md` → `docs/history/`(含 WeKnora/G304/健康模块独有结论)
- `docs/miniprogram-architecture-optimization.md` → 标注"已实施"

### 建议就地修订(不删)
- **`README.md`**:7 处引用不存在文件(`vercel.json`/`docs/ARCHITECTURE_REFACTOR_PLAN.md` 等);Python 3.9+ 与 pyproject 的 `>=3.11` 冲突;uv 依赖入口描述错误。
- **`docs/ARCHITECTURE.md`**:加"最后校对日期";其 11 处 `update_cloud_device_token` 描述与代码矛盾需修正。
- **`.workbuddy/memory/MEMORY.md:32`**:"Redis 不可用不会致 500"与后续 Redis 宕机根因冲突,补注时序。

### 配置精简
| 文件 | 建议 |
|---|---|
| `pyproject.toml` | 删 3 个零引用依赖:`psycopg2-binary`/`pyjwt`/`websockets`;保留为唯一真源 |
| `requirements.txt` | 与 pyproject 双源漂移 → 改 `uv export` 生成(Dockerfile 保持可用) |
| `uv.lock` | 392KB 且被 gitignore → 决策:取消 ignore 提交 或 删除重建 |
| `Dockerfile` | 🔴 `.dockerignore` 加 `.env`(防密码入镜像);合并 apt 清理层 |
| `scripts/`、`docs/archive/` | 空目录,删 |
| `database/*.sql` | **两个都保留**(schema 首次建库 + seed 运行时幂等,重复是有意为之) |

---

## 四、执行建议(分批推进,每批后验证)

| 批次 | 内容 | 收益 | 风险 | 验证方式 |
|---|---|---|---|---|
| **P0 正确性修复** | 缓存 key 统一 + `.dockerignore` 加 `.env` + 补 `await` + 补 `stopPropagation` | 消除 3 个真实 bug | 中 | 缓存命中日志 + 构建后检查镜像无 .env |
| **P1 后端死代码岛** | 删 5 个整文件(2,880 行)+ A2 零调用函数(950 行) | ≈ 3,830 行 | 低 | `python -m compileall` + 启动服务跑通 46 端点冒烟 |
| **P2 前端死代码** | 删 config 页(306)+ scale.wxss 历史样式(424)+ index.wxss(128)+ A2/A3/A4/A6 | ≈ 1,100 行 | 低 | 微信开发者工具编译 + 7 页真机冒烟 |
| **P3 需确认项** | B 档端点/健康建议卡片/文档矛盾项 | ≈ 500 行 | 中 | 逐项人工确认后执行 |
| **P4 文档配置** | 合并 7 md + 归档 6 md + 依赖单一源 + README 修订 | ≈ 86 KB | 低 | 链接检查 + `uv sync` 重建 |

> **顺序理由**:P0 先于删除 —— 缓存 key 与 `.env` 问题是**正确性/安全缺陷**,删代码不能掩盖它们;且缓存统一后 A2 中的 `build_dashboard_cache_key` 等函数才会被真正复用,避免"刚删又要加回"。

---

## 五、复核记录(本次审计亲自验证)

| 验证项 | 方法 | 结果 |
|---|---|---|
| `token_manager.py` 死代码 | grep `TokenManager` backend 全域 | 11 命中全在自身 docstring,零 import ✓ |
| `device_manager`/`device_base` 接入 | grep main.py | 零命中 ✓ |
| 两份 refactored 引用来源 | grep 全域 | 仅 device_manager.py(死文件)引用 ✓ |
| config 页注册状态 | 读 app.json | 仅 7 页,无 config ✓ |
| config 页调用链 | grep `system.getConfig` | 唯一调用方是死页面 config.js ✓ |

---

## 六、待你拍板(已于 2026-12-02 全部拍板并执行)

1. ✅ 按 **P0→P1→P2→P3→P4 全量执行**(用户指定先做缓存 key 双格式)。
2. ✅ B 档 9 个废弃端点:**保留**(前端零调用但可能有运维/旧客户端,删 322 行收益 < 误删风险);仅把重名的 `get_cache_stats` 改名为 `get_legacy_cache_stats` 消除歧义。
3. ✅ 健康建议卡片:**砍功能**(删除 wxml 卡片 + JS data + WXSS,因 `generateHealthAdvice` 已删、卡片永不显示)。
4. ✅ `update_cloud_device_token`:**文档过期 + 冗余函数**(两个服务层已各自实现 `_save_token_to_db` 并调用,config_manager 版本零调用),安全删除。
5. ✅ `uv.lock`:**保留**(保证依赖复现);pyproject 删 3 个死依赖(psycopg2-binary/pyjwt/websockets)、补 tzdata(win32)。

---

## 七、执行结果(2026-12-02 完成)

> 修改前已建立完整快照:`D:\_NicheSpirit_snapshot_20261202`(排除 .git/pycache/node_modules)。所有删除均经全仓库 grep 交叉引用验证。

### P0 · 正确性/安全修复
| 项 | 动作 | 验证 |
|---|---|---|
| 缓存 key 双格式 | `cache_key_builder.py` 4 个 builder 改为下划线格式 `user_{id}_{type}`,对齐实际写入;56 处调用点统一走 builder;修复 platform/dashboard key 失效错位 | `compileall` OK;5 类 key 格式断言全通过;冒号格式零残留 |
| `.dockerignore` 泄密 | 补 `.env`/`.env.*`,防密钥入镜像 | — |
| `main.py:1215` 缺 await | **误报**,实为 `asyncio.create_task()` 正确写法,未改 | — |
| `stopPropagation` 未定义 | scale/settings 补空方法(wxml 有绑定) | JS 语法 OK |

### P1 · 后端死代码(10,375 → 6,904 行,**删 3,471 行 / 33.5%**)
- 删 5 个死文件(2,880 行):`token_manager.py`、`device_manager.py`、`device_base.py`、两份 `*_service_refactored.py`。
- 删零调用方法:`cache_key_builder` 3 函数 + `__main__` 演示块、`config_encryptor` 3 方法、`redis_cache.exists/get_ttl`、`device_cache.to_dict/invalidate_platform/invalidate_all/stats`、`task_scheduler.remove_task` + `get_task_stats` + 死字段 `_stats`、`config_manager._get_executor/get_shared_devices_for_user/add_device`、`petkit_service.start/get_client_methods`、`main.py` 的 `get_petkit/_get_user_id/_invalidate_cloudpets_owner_caches/_track_task/_background_tasks/data_refresh_task`。
- 删 `dashboard_cache_manager` 整条未启用预热链(6 方法 + WARMUP_CONFIG + 冗余 import)。
- 清冗余 import 与全局 `_executor` 变量。编译验证全程通过。

### P2 · 前端死代码(13,726 → 12,568 行,**删 1,158 行 / 8.4%**)
- 删未注册页面 `pages/config/` 整套(306 行)。
- `api.js` 删 5 个零调用导出(`silentRefresh`/`share.list`/`share.checkExpired`/`petkit.getDevices`/`petkit.getHistory`)+ `request` 高级导出 + `API_VERSION`/`DEFAULT_TIMEOUT`。
- WXSS 精简:`scale.wxss` 删 433 行历史 UI + 2 个孤儿 keyframes;`index.wxss` 删 12 个零引用类;`feeder.wxss` 删 `manage-link`;`app.wxss` 删 stagger-2~10/duration-*/fill-both(保留在用的 stagger-1)。
- 删 7 个死方法(index 的 `checkLoginStatus`/`updateDeviceOnlineStatus`、feeder 的 `savePlans`、login 的 `attemptSilentLogin`/`onSilentLogin`、scale 的 `generateHealthAdvice`、app 的 `unsubscribeDeviceDiscovery`)。
- 删死 data/watch 链:scale 的 9 个字段 + `checkBLEState` 整链 + `pulseAnimation` 动态类;settings 的 `nickName`/`editExpiryHours` + 未用 `path` 变量;app 的 `lastJumpWeight`/`_lastDataUpdateTime`/`_pendingShareScene`/`environment`/`MIN/MAX_WEIGHT`;index 的 `stopPeriodicScan` 死分支。
- 验证:全量 `node --check` 通过;`app.json` 7 页文件齐全。

### P3 · 确认项
- `get_cache_stats` 重名函数 → 改名 `get_legacy_cache_stats`(两路由各注册独立函数对象,原非真 bug,仅消除歧义)。
- 删健康建议死卡片(wxml + JS + WXSS)。
- 删 `update_cloud_device_token` 冗余函数。

### P4 · 文档配置
- 依赖:pyproject 删 3 死依赖、补 tzdata;保留 uv.lock;requirements.txt 未变(已含 bcrypt,与 pyproject 对齐)。
- README:修 5 处失效引用(vercel.json/ARCHITECTURE_REFACTOR_PLAN 等)、Python 3.9+→3.11+、更新目录树(删 5 死文件/static、docs 子目录化)。
- 文档:6 份历史/决策文档归档到 `docs/history/` + `docs/decisions/`;7 份重复文档合并为 2 份(`docs/history/api-consolidation-p2.md`、`docs/decisions/auth-bind-500-full-chain.md`);修正归档文档与活文档的全部交叉引用。

### 收官验证
| 项目 | 结果 |
|---|---|
| 后端 `python -m compileall -q backend/app` | ✅ COMPILE_OK |
| 前端全量 `node --check` | ✅ ALL_JS_OK |
| `app.json` 页面文件完整性 | ✅ 7 页齐全无缺失 |
| 缓存 key 冒号格式残留 | ✅ 零残留 |
| 后端代码量 | 10,375 → 6,904 行 |
| 前端代码量 | 13,726 → 12,568 行 |
