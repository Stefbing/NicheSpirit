# NicheSpirit (冷门器灵)

> 智能家居管理中心 - 统一控制您的智能设备

NicheSpirit 是一个微信小程序 + FastAPI 后端的智能家居管理中心，旨在通过一个统一的入口管理不同品牌的智能设备。目前支持 PetKit（小佩）猫厕所、CloudPets（云宠）智能喂食器以及小米体脂秤（通过小程序直连）。

## 🌟 功能特性

### 1. 猫厕所 (PetKit)
*   **状态监控**: 实时查看设备在线状态、今日如厕次数
*   **远程控制**: 支持手动触发清理、除臭操作
*   **准确统计**: 使用 pypetkitapi 原生统计方法，确保数据准确性
*   **多设备支持**: 自动发现账号下的所有兼容设备（如 MAX2 等）
*   **历史统计**: 查看过去7天的如厕统计

### 2. 智能喂食器 (CloudPets)
*   **喂食计划**: 查看、添加、修改、删除定时喂食计划，支持多时段、多份数设置
*   **手动喂食**: 支持远程手动出粮
*   **数据统计**: 查看今日已出粮份数统计
*   **智能重连**: 自动处理 Token 过期问题 (401 错误自动重登)
*   **实时状态**: 查看喂食器在线状态和剩余粮量

### 3. 健康监测 (小米体脂秤)
*   **直连模式**: 小程序直接通过蓝牙连接小米体脂秤，无需后端中转，响应更快
*   **数据分析**: 自动计算 BMI、体脂率、肌肉量、水分、内脏脂肪等级、骨量及基础代谢率 (BMR)
*   **历史记录**: 后端存储并展示近期体重记录趋势
*   **多成员支持**: 支持添加家庭成员，为每个人记录健康数据
*   **智能匹配**: 自动根据体重匹配家庭成员
*   **时段去重**: 按早/午/晚/宵夜时段覆盖更新，避免重复记录

### 4. 设备分享
*   **安全分享**: 通过 SHA256 令牌安全分享设备给家人
*   **时效控制**: 分享链接 24 小时自动过期
*   **权限管理**: 查看、撤销分享记录

## 🛠️ 技术栈

*   **后端**: Python 3.12 (FastAPI, SQLModel, Uvicorn)
*   **前端**: 微信小程序 (原生开发)
*   **数据库**: MySQL 8.0+
*   **缓存**: Redis (分层缓存策略)
*   **部署**: Vercel Serverless / 本地服务器
*   **第三方库**:
    *   `pypetkitapi` - PetKit API 客户端
    *   `httpx` - CloudPets HTTP 客户端
    *   `sqlmodel` - SQLModel ORM
    *   `redis` - Redis 客户端
    *   `python-dotenv` - 环境变量管理

## 🚀 快速开始

### 1. 本地开发 (Local Development)

#### 环境准备
*   Python 3.11+（与 `pyproject.toml` 的 `requires-python` 一致）
*   uv (推荐使用 uv 管理 Python 环境和依赖)
*   微信开发者工具
*   Redis (可选，用于缓存)

#### 步骤 1: 安装 uv

如果你尚未安装 `uv`，请在终端中执行以下命令：

**Windows (CMD)**
```cmd
powershell -c "Set-ExecutionPolicy RemoteSigned -Scope CurrentUser -Force; irm https://astral.sh/uv/install.ps1 | iex"
```

**Windows (PowerShell)**
```powershell
Set-ExecutionPolicy RemoteSigned -Scope CurrentUser -Force; irm https://astral.sh/uv/install.ps1 | iex
```

**macOS/Linux**
```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

**提示**：安装完成后，如提示命令找不到，请确保将 `C:\Users\YourUsername\.local\bin` 自动或手动加入了系统的环境变量 Path 中，并重启终端。

#### 步骤 2: 一键同步环境与依赖

在项目根目录下，无需手动创建虚拟环境，直接运行以下命令：

```powershell
uv sync
```

`uv` 会自动为你创建 `.venv` 虚拟环境，并根据 `pyproject.toml` + `uv.lock` 极速同步安装所有依赖（`requirements.txt` 仅供 Docker 构建使用，由 `uv export` 派生）。

#### 步骤 3: 数据库配置

**数据库初始化（重要）**：本项目的表结构与全局配置初始化分离，请按以下顺序操作，避免"配置缺失导致接口 500"：

1. **首次建库（全新数据库）**：执行 `database/schema_mysql.sql` 一次性完成建表 + 全局配置写入。
   ```bash
   mysql -u<user> -p <database> < database/schema_mysql.sql
   ```
   ⚠ 该脚本含 `DROP TABLE`，**仅用于全新库**，切勿在有数据的库上重复执行。

2. **日常部署 / 重启**：**无需手动执行任何 SQL**。应用启动时 `backend/app/models/db.py` 的 `init_db()` 会：
   - 用 `SQLModel.metadata.create_all` 自动补齐缺失表（表已存在则跳过，不破坏数据）；
   - 自动执行 `database/seed_config.sql` 完成全局配置（微信 AppID/Secret、Token 有效期等）的**幂等 seed**，确保配置始终存在于 `systemconfig` 表。

**本地开发**：默认使用硬编码的数据库连接（已在代码中配置，从 `.env` 读取 `MYSQL_*`）。

**生产部署**：在 Vercel/服务器环境变量中设置 `DATABASE_URL`
```
DATABASE_URL=mysql+pymysql://user:password@host:3306/database
```

**配置优先级**（绑定登录 / 静默登录依赖的微信凭证）：
```
systemconfig 表（seed_config.sql 自动写入，内置真实值）  >  .env / 环境变量（仅兜底覆盖）
```
> 若需覆盖微信凭证，在 `.env` 中设置 `WECHAT_APPID` / `WECHAT_SECRET` 即可，无需改代码或 SQL。

**注意**：
- 账号密码通过小程序首次登录后会自动保存到数据库。
- 所有配置项存储在数据库的 `systemconfig` 表中，由 seed 脚本与运行时代码共同维护。
- 请将本地生成的 `.venv/` 目录加入 `.gitignore` 中，切勿提交。

#### 步骤 4: 启动后端服务

利用 `uv run` 命令，你无需手动激活虚拟环境，它会自动在当前项目的 `.venv` 中安全运行：

```powershell
uv run uvicorn backend.app.main:app --reload --host 0.0.0.0 --port 8000
```

启动成功后会看到：
```
INFO:     Uvicorn running on http://0.0.0.0:8000 (Press CTRL+C to quit)
INFO:backend.app.services.cloudpets_service:Initializing CloudPets Service...
INFO:backend.app.services.petkit_service:Initializing PetKit Service...
PetKit 服务连接成功
INFO:     Application startup complete.
```

访问 `http://localhost:8000/docs` 查看 Swagger API 文档。

**测试连接**：
- 访问 http://localhost:8000/api/dashboard/data 查看设备数据
- 访问 http://localhost:8000/api/petkit/devices-stats 查看猫厕所状态

#### 步骤 5: 启动小程序

1. 使用微信开发者工具导入 `miniprogram` 目录。
2. 修改 `miniprogram/app.js` 中的 `apiBaseUrl`:
    ```javascript
    globalData: {
      apiBaseUrl: "http://localhost:8000",  // 本地联调地址
      environment: "development"           // development | production
    }
    ```
3. 点击"编译"即可在模拟器中预览。

### 2. Vercel 远程部署 (Deployment)

本项目已针对 Vercel Serverless 环境进行优化。

#### 方法 A: Vercel CLI (推荐测试)
1.  安装 CLI: `npm install -g vercel`
2.  登录: `vercel login`
3.  部署: 在根目录运行 `vercel`，一路回车即可。
4.  配置环境变量: 在 Vercel 控制台添加 `ACCOUNT` 和 `PASSWORD`。

#### 方法 B: Git 自动部署 (推荐生产)
1.  将代码推送到 GitHub。
2.  在 Vercel 控制台导入项目。
3.  配置环境变量 (`ACCOUNT`, `PASSWORD`, `DATABASE_URL` 等)。
4.  点击 Deploy。

## 📁 目录结构

```
NicheSpirit/
├── backend/                 # FastAPI 后端服务
│   ├── app/
│   │   ├── main.py                 # 应用入口与路由
│   │   ├── services/              # 设备服务层
│   │   │   ├── petkit_service.py         # PetKit 服务
│   │   │   └── cloudpets_service.py      # CloudPets 服务
│   │   ├── utils/                  # 工具层
│   │   │   ├── config_manager.py        # 配置管理
│   │   │   ├── config_encryptor.py     # 配置加密
│   │   │   ├── device_cache.py          # 设备缓存
│   │   │   ├── cache_key_builder.py     # 缓存 Key 构建器（唯一真源）
│   │   │   ├── redis_cache.py           # Redis 缓存
│   │   │   └── dashboard_cache_manager.py  # Dashboard 缓存管理
│   │   ├── models/                 # 数据模型层
│   │   │   ├── models.py               # SQLModel 模型
│   │   │   └── db.py                   # 数据库引擎
│   │   ├── scheduler/             # 调度层
│   │   │   ├── task_scheduler.py       # 任务调度器
│   │   │   └── data_sync.py            # 数据同步
│   │   └── share_routes.py        # 分享路由
├── miniprogram/            # 微信小程序源码
│   ├── app.js                  # 全局逻辑
│   ├── app.json               # 小程序配置
│   ├── pages/                 # 页面
│   │   ├── login/                # 登录页
│   │   ├── index/                # 首页（Dashboard）
│   │   ├── feeder/               # 喂食器页
│   │   ├── litterbox/           # 猫厕所页
│   │   ├── scale/                # 体脂秤页
│   │   ├── settings/             # 设置页
│   │   └── privacy/              # 隐私协议页
│   ├── utils/                  # 工具
│   │   ├── cloud_request.js      # 云请求工具
│   │   └── ble_scale.js          # 蓝牙体脂秤工具
│   └── services/               # 服务层
│       └── api.js                 # 统一 API 服务层
├── docs/                   # 文档
│   ├── ARCHITECTURE.md                    # 架构基线文档
│   ├── history/                           # 历史实施记录（已归档）
│   └── decisions/                         # 决策记录（多端放弃、bind 500 根因链）
├── requirements.txt          # Python 依赖（Docker 构建用）
├── pyproject.toml         # Python 项目配置（依赖唯一真源）
├── uv.lock                # 依赖锁定文件
└── README.md              # 项目说明文档
```

## 📡 API 文档

### 认证 API

| 方法 | 路径 | 说明 |
|------|------|------|
| POST | `/api/auth/bind` | 账密登录 + OpenID 绑定 (含冲突检测) |
| POST | `/api/auth/silent-login` | 静默免密登录 |
| GET | `/api/auth/check-phone` | 查询手机号是否已注册 |
| POST | `/api/auth/change-password` | 修改密码 |
| POST | `/api/auth/delete-account` | 注销账号 |
| GET | `/api/auth/check-config` | 检查用户设备配置状态 |

### Dashboard API

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/dashboard/data` | 聚合仪表盘数据 (设备列表+统计) |

### 设备管理 API

| 方法 | 路径 | 说明 |
|------|------|------|
| POST | `/api/devices/add` | 添加云设备 (validate + persist + cache flush) |
| DELETE | `/api/devices/{device_key}` | 删除设备 (软删除) |
| POST | `/api/devices/scale/bind` | 绑定 BLE 体脂秤 |
| GET | `/api/devices/scale/bound` | 查询已绑体脂秤 |

### PetKit API

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/petkit/devices` | 设备列表 |
| POST | `/api/petkit/clean` | 触发清理 |
| POST | `/api/petkit/deodorize` | 触发除臭 |
| GET | `/api/petkit/stats` | 今日统计 |
| GET | `/api/petkit/history` | 历史统计 (7天) |
| GET | `/api/petkit/devices-stats` | 设备+统计合并 |

### CloudPets API

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/cloudpets/servings_today` | 今日已出粮 |
| POST | `/api/cloudpets/feed` | 手动喂食 |
| GET | `/api/cloudpets/plans` | 获取喂食计划 |
| POST | `/api/cloudpets/plans` | 新增喂食计划 |
| PUT | `/api/cloudpets/plans/{plan_id}` | 修改喂食计划 |
| DELETE | `/api/cloudpets/plans/{plan_id}` | 删除喂食计划 |
| GET | `/api/cloudpets/feeder/status` | 喂食器实时状态 |

### 家庭成员 API

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/family-members` | 获取成员列表 |
| POST | `/api/family-members` | 添加成员 |
| PUT | `/api/family-members/{member_id}` | 更新成员 |
| DELETE | `/api/family-members/{member_id}` | 软删除成员 |
| GET | `/api/family-members/{member_id}/history` | 成员体重历史 |

### 体脂秤 API

| 方法 | 路径 | 说明 |
|------|------|------|
| POST | `/api/scale/measurements` | 创建测量记录 (时段去重) |
| GET | `/api/scale/members` | 获取体脂秤成员 (含最近体重) |
| PUT | `/api/scale/members/{member_id}` | 更新体脂秤成员 |

### 系统配置 API

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/system/config` | 获取系统配置 (密码掩码) |
| POST | `/api/system/config` | 保存系统配置 |

### 分享 API

| 方法 | 路径 | 说明 |
|------|------|------|
| POST | `/api/share/create` | 创建分享 |
| POST | `/api/share/accept` | 接受分享 |
| GET | `/api/share/list` | 查询分享记录 |
| POST | `/api/share/revoke` | 撤销分享 |

### 缓存管理 API (管理端点)

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/admin/cache/stats` | 缓存命中率统计 |
| POST | `/api/admin/cache/invalidate` | 缓存失效 |

## 🔧 核心设计

### 1. Token 鉴权
- 无 JWT，使用 `secrets.token_hex(32)` + SHA256 哈希存储于 `user.token_hash`
- Token 有效期：30天（可配置）
- 滑动窗口续期：剩余时间 < 阈值时自动延长

### 2. 设备配置加密
- XOR + Base64 轻度混淆存储于 `systemconfig` 表
- 云设备凭据（account/password）加密存储
- 骨盐量计算公式：`0.0404 * weight`（向 ZeppLife 靠拢）

### 3. 缓存策略
- **DeviceCache**：内存缓存，启动时全量加载，惰性重建
- **Redis 缓存**：分层缓存策略（L1: 300秒，L2: 600秒）
- **缓存预热**：数据同步完成后自动预热 Dashboard 缓存
- **缓存失效**：设备增删、配置变更时自动失效相关缓存

### 4. Token 双写
- 每次云 API 调用后，最新 token/session 同时写回 DB 的 `key='token'` 设备配置组 + DeviceRecord 惰性重建
- 确保 Token 一致性，避免过期

### 5. BLE 发布-订阅
- 全局单次扫描，多页面订阅广播数据
- 条件启动：仅当 DeviceCache 检测到当前用户存在 `platform='xiaomi'` 且 `is_complete=true` 的设备时，前端才启动 BLE 扫描

### 6. 体脂计算 (向 ZeppLife 靠拢)
- **FFM 公式**：`ffm = (0.49 * impedanceIndex) + (0.20 * weight) - (0.21 * age) + 16.0`
- **水分率**：`waterPercent = (finalFFM * 0.686 / weight) * 100`
- **蛋白质率**：`proteinPercent = (finalFFM * 0.264 / weight) * 100`
- **骨盐量**：`boneMass = 0.0404 * weight`
- **肌肉量**：`muscleMass = finalFFM - boneMass`
- **内脏脂肪**：`visceralFat = (bmi * 0.60) + (age * 0.15) - 8.5`
- **基础代谢**：`bmr = (10 * weight) + (6.25 * heightCm) - (5 * age) + 5 - 89`

## 📊 最近更新

### 2026-06-12
1. **架构重构 P0 阶段完成**
   - 创建设备抽象层 (`device_base.py`)
   - 重构 PetKitService 和 CloudPetsService
   - 实现 DeviceManager
   - 优化 Token 管理

2. **Dashboard 缓存增强**
   - 创建 Dashboard 缓存管理器（分层缓存策略）
   - 优化数据同步任务（缓存预热）
   - 重构 Dashboard API（提高缓存命中率）
   - 添加缓存监控 API

3. **P1 阶段任务完成**
   - 修复分享功能缓存 Key 不一致问题
   - 创建前端统一 API 服务层 (`services/api.js`)

4. **体脂计算公式校准**
   - 向 ZeppLife 靠拢，提高计算准确性
   - 修正骨盐量、蛋白质率、内脏脂肪、基础代谢公式

### 2026-06-11
1. **Bug 修复**
   - 修复设备添加/删除后 Dashboard 缓存未失效问题
   - 修复 `device_manager.py` 编译错误（缺少 `async` 关键字）
   - 修复 `main.py` 中 `CACHE_TTL` 未定义问题

## ❓ 常见问题 (FAQ)

### 启动相关

**Q: SSL 证书验证失败？**
```
[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed
```
**解决**：在 `.env` 中添加或修改：
```ini
PETKIT_DISABLE_SSL_VERIFY=true
```
*注意：这仅适用于开发环境，生产环境应修复 SSL 证书*

**Q: 数据库连接失败？**
```
Can't connect to MySQL server
```
**解决**：
1. 检查 MySQL 服务是否运行
2. 确认 DATABASE_URL 配置正确
3. 检查防火墙/安全组配置（云数据库需开放 3306 端口）

**Q: integer out of range 错误？**
```
(pymysql.err.DataError) (1264, "Out of range value for column 'updated_at'")
```
**解决**：这是时间戳字段溢出问题，已在代码中修复。如仍有此错误，执行以下 SQL：
```sql
UPDATE systemconfig SET updated_at = updated_at / 1000 WHERE updated_at > 10000000000;
```

### 功能相关

*   **喂食计划修改后未刷新？**
    *   前端已实现乐观更新 + 强制刷新机制。如仍有问题，请检查网络连接。
*   **PetKit 今日如厕次数显示不准确？**
    *   已修复！现在系统会优先从官方统计接口获取真实的今日数据，如果接口不可用则会给出明确提示。
*   **CloudPets 控制失败 (401)？**
    *   后端会自动尝试重新登录并更新 Token。如果持续失败，请检查账号密码是否正确。
*   **Vercel 部署报错 "Read-only file system"？**
    *   这是因为 Serverless 环境不支持写入本地文件。本项目已配置在 Vercel 环境下使用 MySQL 数据库。

### 网络相关

**Q: PetKit API 连接失败？**
```
Cannot connect to host api.petkit.cn:443
```
**解决**：
1. 检查网络连接是否正常
2. 可能是 PetKit 服务器暂时不可用
3. 系统会自动重试，稍后再试即可

## 📝 维护者

*   [Stefbing](https://github.com/Stefbing)
*   Trae (AI Assistant)
*   Senior Developer (高级开发工程师)

## 📄 许可证

MIT License

---

## 🚧 开发指南

### 添加新设备类型

1. 创建设备服务类，继承 `DeviceBase`：
   ```python
   from backend.app.services.device_base import DeviceBase
   
   class MyDeviceService(DeviceBase):
       @property
       def platform(self) -> str:
           return 'my_platform'
       
       async def initialize(self, config: Dict[str, Any]) -> bool:
           # 实现初始化逻辑
           pass
   ```

2. 注册设备类型：
   ```python
   from backend.app.services.device_manager import DeviceManager
   
   DeviceManager.register_device('my_platform', MyDeviceService)
   ```

3. 添加前端页面和 API 调用。

### 缓存策略调整

1. 修改 `backend/app/utils/dashboard_cache_manager.py` 中的 `CACHE_TTL` 配置
2. 修改 `backend/app/scheduler/data_sync.py` 中的同步间隔
3. 重启后端服务

### 数据库迁移

本项目使用 SQLModel，支持自动迁移。修改模型后，重启应用即可自动更新表结构。

**注意**：生产环境建议使用数据库迁移工具（如 Alembic）进行版本控制。

---

## 📚 参考资料

*   [FastAPI 官方文档](https://fastapi.tiangolo.com/)
*   [微信小程序开发文档](https://developers.weixin.qq.com/miniprogram/dev/framework/)
*   [SQLModel 官方文档](https://sqlmodel.tiangolo.com/)
*   [Redis 官方文档](https://redis.io/docs/)
*   [ZeppLife 体脂计算公式](https://www.zepp.com/)

---

**最后更新**：2026-06-12
