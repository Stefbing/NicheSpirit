# NicheSpirit 多端化架构与表结构评估报告

> 评估目标:在**尽量不改动现有后端**的前提下,前端由「仅微信小程序」扩展为「Web 优先 + 小程序共存」,最终以 Web 取代小程序;仍须保留**手机号**与**蓝牙(BLE)**能力,用于各类冷门设备的绑定与控制。
> 评估范围:后端架构、数据库表结构、客户端能力边界。页面视觉设计不在本阶段范围(后续按「简约大气」风格单独立项)。

---

## 一、结论速览

| 评估维度 | 结论 | 严重度 |
|---|---|---|
| 接口层多端无关性 | ✅ **良好**。46 个 REST/JSON 接口 + Bearer Token,无微信传输层耦合,Web 可直接复用 | — |
| 手机号能力 | ✅ **表结构已支持**(`user.phone_number` 唯一索引);当前也是手动输入,Web 可直接复用 | 低 |
| 一键获取手机号(微信 `getPhoneNumber`) | ❌ 小程序独有,Web 无对应能力;需新增短信验证码通道(当前**完全没有**) | 中 |
| 蓝牙能力(表结构) | 🟡 **已有雏形**(`systemconfig.key='ble_address'`),但无独立设备表、无 BLE 元数据、同平台多设备会互相覆盖 | **高** |
| 蓝牙能力(客户端可行域) | ❌ **致命**。Web Bluetooth 在 iOS 全域 + 微信内置浏览器**完全不支持** | **阻断** |
| 多端并发登录 | ❌ **必须改**。`user.token_hash` 为单列唯一 → 多端互踢,且会与小程序静默刷新形成「乒乓登出」 | **高** |
| Web 端登录入口 | ❌ **缺失**。`/api/auth/bind` 强制要求微信 `code`,Web 无 code → **当前 Web 无法登录** | **高** |
| 「Web 取代小程序」整体可行性 | ⚠️ **仅部分成立**。非蓝牙场景可完全取代;蓝牙场景仅在 Android Chromium 系浏览器成立,**iPhone 与微信浮窗内均不可行** | **阻断** |

**一句话结论**:表结构对「多端」的基本盘(账号/数据归属)是够用的,但对「多端并存」和「蓝牙设备目录」明显不足;而**真正卡死「Web 取代小程序」的不是后端,是 Web Bluetooth 的平台支持边界**——这需要先做产品决策,而非架构决策。

---

## 二、现状架构盘点

### 2.1 技术栈与分层

| 层 | 现状 |
|---|---|
| 后端 | FastAPI + SQLModel + MySQL(`auto_home` 库)+ Redis(缓存层) |
| 鉴权 | 自研 Token(SHA256 哈希存 `user.token_hash`),`Depends(get_current_user)` 统一注入 |
| 接口风格 | REST/JSON,`Authorization: Bearer <token>`,46 个端点(main.py 38 + share_routes 8) |
| CORS | `allow_origins=["*"]`,`allow_credentials=True`(main.py:280) |
| 小程序端 | 原生小程序;`services/api.js` 为唯一数据出口;`utils/cloud_request.js` 统一网络层(401 单飞静默刷新) |
| BLE 端 | `utils/ble_scale.js`(协议解析)+ `BLEBridge`(`wx.*` 封装)+ `app.js` 被动广播扫描 |

### 2.2 值得肯定的既有设计

- **接口层天然多端无关**:业务全走 REST + Bearer,没有把微信 `code`/`session_key` 编进传输协议 → Web 端接入成本主要在「认证入口」而非「业务接口」。
- **网络层已收口**:`api.js` 是唯一业务数据出口,前端换端时改造成本可控。
- **BLE 协议已解耦**:`ble_scale.js` 的解析逻辑是纯函数(`Uint8Array` 数学运算 + 常量表),**100% 可跨端复用**;只有 `BLEBridge` 这层 `wx.*` 调用是平台绑定的。
- **设备凭据加密存储**:`systemconfig.is_encrypted` + `ConfigEncryptor`,设备账号密码不裸存。

---

## 三、表结构评估(核心)

全库仅 **6 张表**:`user`、`systemconfig`、`family_member`、`weightrecord`、`device_share`、`shared_device_config`。

### 3.1 逐表 × 三维度矩阵

| 表 | 多端支持 | 手机号支持 | 蓝牙支持 | 说明 |
|---|---|---|---|---|
| `user` | 🟡 部分 | ✅ | — | `phone_number` 唯一索引✅;`token_hash` **单列唯一** ❌;无 `client_type` |
| `systemconfig` | ✅ | — | 🟡 雏形 | 复用为设备载体:靠 `platform`+`device_name` 区分设备;BLE 靠 `key='ble_address'` 识别 |
| `family_member` | ✅ | — | — | 纯 `user_id` 归属,与端无关 |
| `weightrecord` | ✅ | — | — | 纯 `user_id` 归属,与端无关 |
| `device_share` | ✅ | — | — | `from_user_id`/`to_user_id`,无 openid 耦合 |
| `shared_device_config` | ✅ | — | — | 同上 |

**结论**:凡是以 `user_id` 为归属键的表(`family_member`/`weightrecord`/`device_share`/`shared_device_config`)对多端**零改造**,这是重构成本低的关键。

### 3.2 关键缺口一:设备没有一等实体(影响最大)

当前**没有 `device` 表**,设备身份散落在 `systemconfig` 里:

```python
# device_cache.py:86-127  —— 设备缓存的重建逻辑
temp[uid][plat] = {           # ← 聚合键是 (user_id, platform)
    'platform': plat,
    'device_name': row.device_name or plat,
    'keys': {},               # ← 同 platform 的所有 key/value 被合并进一个 dict
}
...
'is_ble': 'ble_address' in keys,   # ← BLE 判定全靠这一个 key 是否存在
```

由此产生三个结构性缺陷:

| 缺陷 | 后果 | 影响面 |
|---|---|---|
| 聚合键是 `platform`,不是设备 | **同一用户同平台多台设备会互相覆盖**(后写入的 `device_name` 胜出,keys 混合) | 直接冲突「各类冷门设备」需求 |
| BLE 元数据仅 `ble_address` 一个字段 | 无 `model` / MAC 类型 / 协议版本 / 配对密钥 / 固件版本 → 无法支撑协议分支与固件升级 | 冷门设备一多就需硬编码 |
| 无设备能力声明 | 无法表达「该设备支持 BLE 控制还是仅云控制」,前端只能靠 `is_ble` 猜 | 多端降级策略无法数据驱动 |

> 补充:`device_key` 定义为 `f"{platform}_{device_name}"`,实际常退化为 `cloudpets_cloudpets` 这类「品牌_品牌」——说明 `platform` 字段被**同时**当作「厂商」和「设备标识」使用,语义已过载。

### 3.3 关键缺口二:Token 单会话,直接阻断多端

```python
# main.py:2016-2017(bind)、2085-2086(silent-login)、2190-2191(refresh)
raw_token, token_hash, expires_at = await generate_session_token()
user.token_hash = token_hash          # ← 覆盖式写入,一个用户只有一个 token
```

配合 `user.token_hash` 的 `UNIQUE KEY uk_token_hash`,以及 `get_current_user` 的匹配校验:

```python
# main.py:716-724
user = session.exec(select(User).where(User.token_hash == token_hash)).first()
if not user:
    raise HTTPException(401, {"code": "TOKEN_INVALID", ...})
```

**必然结果**:Web 登录 → 小程序 token 失效 → 小程序 `cloud_request.js` 检测 401 后**静默重新登录**(`wx.login` + `/api/auth/refresh`)→ 把 Web 踢下线 → Web 再登录……形成**「乒乓登出」**。这不是体验问题,是功能不可用。

> 注意:`backend/app/utils/token_manager.py` 是**死代码**(除自身 docstring 外无任何引用),不要误以为它是多会话实现;它同样是单会话模型。

### 3.4 关键缺口三:没有「不依赖微信 code」的登录入口

```python
# main.py:1853-1858
class BindLoginRequest(BaseModel):
    account: str
    password: str
    code: str          # ← 必填
    force_bind: bool = False
    skip_bind: bool = False   # ← 即使 skip_bind=True 也救不了

# main.py:1884-1887
# --- 2. 向微信换取 openid ---
wx_data = await wx_code2session(code)   # ← 在任何分支之前就执行
```

`skip_bind=True` 的语义是「跳过 openid 绑定」,**但 `wx_code2session(code)` 仍在第 2 步无条件执行**;且 `/api/auth/silent-login`、`/api/auth/refresh` 同样依赖 `wx.login` 的 `code`。

**因此:Web 端目前根本无法登录**——这是「尽量不改后端」这一约束下**唯一无法绕过**的改动点。

### 3.5 手机号能力评估

| 场景 | 现状 | Web 可行性 |
|---|---|---|
| 手机号作为账号 | ✅ `user.phone_number` 唯一索引,是唯一登录标识 | ✅ 直接复用 |
| 手动输入手机号 | ✅ 当前即此方案(小程序**并未使用** `getPhoneNumber`) | ✅ 直接复用,零成本 |
| 一键获取微信手机号 | ❌ 未使用;且该能力为小程序独有(需主体认证,部分场景收费) | ❌ Web 无对应能力 |
| 短信验证码 | ❌ **完全不存在**:无 `sms_code` 表、无短信服务商接入 | ⚠️ 需新增(表 + 三方服务) |

**关键判断**:因为现有产品**本来就是手动输入手机号**,「Web 须支持获取手机号」这一诉求**不需要任何改造**即可满足。只有当产品要求「一键取号」时,才需要为 Web 补短信通道。

---

## 四、致命外部约束:「Web 取代小程序」的可行边界

这一节是本次评估中**优先级最高**的内容——它决定方案取舍,且属于产品决策而非技术决策。

### 4.1 Web Bluetooth 支持现状(2026-09 实测核验)

| 环境 | Web Bluetooth | 说明 |
|---|---|---|
| Android Chrome / Edge / Samsung / Opera / **UC** | ✅ 支持 | 需 HTTPS + 用户手势 |
| **微信内置浏览器(Android,X5 内核)** | ❌ **不支持** | 明确不支持,多个来源一致 |
| **iOS / iPadOS 全部浏览器** | ❌ **不支持** | Safari 3.1–26.5 均 not supported;iOS 强制 WebKit,Chrome/Edge 同命 |
| 微信内置浏览器(iOS,WKWebView) | ❌ 不支持 | 继承 Safari 限制 |
| Firefox(桌面 + 移动) | ❌ 不支持 | Mozilla 基于隐私立场拒绝 |
| 桌面 Chrome / Edge / Opera | ✅ 支持 | 可作调试与桌面场景 |
| 全球覆盖率 | ~77% | caniuse 2026-04 |

### 4.2 三个叠加的硬冲突

1. **「浮窗」与「蓝牙」互斥**:微信浮窗确实支持第三方网页(✅ 最多 5 个),但**浮窗内 H5 运行在微信内置浏览器中,而该环境不支持 Web Bluetooth**。即:你希望的「Web 固定在浮窗 + 蓝牙控制」这一组合,在当前平台上是**不可能实现的**。

2. **iPhone 是硬伤**:iOS 上不存在任何支持 Web Bluetooth 的浏览器(iOS 强制 WebKit)。**如果目标用户包含 iPhone,Web 版无法承载任何蓝牙功能**,除非改用 App(原生/Capacitor 壳)或保留小程序。

3. **即使安卓 Chrome,现有体验也难以复刻**:当前体脂秤功能依赖**被动广播持续扫描**:
   ```javascript
   // app.js:359-410
   wx.openBluetoothAdapter()                    // 持续扫描
   wx.startBluetoothDevicesDiscovery({allowDuplicatesKey: true, interval: 300})
   wx.onBluetoothDeviceFound(...)               // 被动接收广播
   // 解析 device.serviceData / device.advertisData  → 站上秤自动出数
   ```
   而 Web Bluetooth 的模型是「`requestDevice()` 弹窗选择 → GATT 连接」,**无后台扫描、无原生广播枚举**;`watchAdvertisements()`(Chrome 78+)为实验性且受限。**「站上秤自动出数」这种免交互体验在 Web 上基本无法实现**——这是体验层的关键落差,不是代码问题。

### 4.3 可行性判定

| 能力 | Web(Android Chromium) | Web(微信浮窗内) | Web(iOS) | 小程序 |
|---|---|---|---|---|
| 账号/看板/数据/分享/家庭成员 | ✅ | ✅ | ✅ | ✅ |
| 云端设备控制(小佩喂食器/猫厕所等) | ✅ | ✅ | ✅ | ✅ |
| BLE 主动连接控制 | ✅ | ❌ | ❌ | ✅ |
| BLE 被动广播(体脂秤自动出数) | ⚠️ 极难 | ❌ | ❌ | ✅ |

---

## 五、建议方案

### 方案 A(推荐):Web 优先 + 小程序作为 BLE 补位

- **Web 承载**:账号、看板、设备数据与历史、分享、家庭成员、体脂趋势等**全部非 BLE 场景**(占功能面绝大多数)
- **小程序保留**:仅 BLE 配网 / 直连控制,可大幅瘦身
- **后端改动**:最小集(见 §6)
- **优点**:一次性拿到「Web 体验更流畅」的收益,iPhone 用户不丢蓝牙,风险最低
- **代价**:需维护两个客户端(但可共享协议层与 API 层)

### 方案 B(激进):纯 Web + BLE 优雅降级

- iOS 与微信内检测 `navigator.bluetooth` 缺失 → 隐藏/置灰蓝牙入口并给出引导
- **风险**:iPhone 用户核心功能缺失,需产品侧确认可接受

### 方案 C(长期终局):Web + 原生壳

- 用 Capacitor / React Native 包装 Web 代码,通过原生插件获得 iOS BLE
- **本质是「做 App」**,不再是「纯 Web」;获得全平台蓝牙能力,代价是上架与分发成本

> **建议**:先按方案 A 落地(投入小、风险低、收益即时),同时用方案 B 的能力探测作为 Web 端的基础设施(反正都要写),把方案 C 作为 iOS 蓝牙诉求的最终解法评估。

---

## 六、改造清单(可直接实施)

### 6.1 表结构改造(按优先级)

**P0 — 多端会话表(必须先做)**

```sql
CREATE TABLE `user_session` (
  `id`           BIGINT AUTO_INCREMENT PRIMARY KEY,
  `user_id`      INT          NOT NULL,
  `token_hash`   VARCHAR(64)  NOT NULL COMMENT 'SHA256(raw_token)',
  `client_type`  VARCHAR(16)  NOT NULL COMMENT 'web/mp/ios/android',
  `device_label` VARCHAR(100) DEFAULT NULL COMMENT '设备描述,便于用户管理会话',
  `user_agent`   VARCHAR(512) DEFAULT NULL,
  `ip`           VARCHAR(64)  DEFAULT NULL,
  `expires_at`   BIGINT       NOT NULL,
  `last_used_at` BIGINT       DEFAULT NULL,
  `revoked_at`   BIGINT       DEFAULT NULL,
  `created_at`   BIGINT       NOT NULL,
  UNIQUE KEY `uk_token_hash` (`token_hash`),
  INDEX `idx_user_active` (`user_id`, `revoked_at`, `expires_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='多端会话表';
```
配套:`user.token_hash`/`token_expires_at` 保留一个版本作过渡,`get_current_user` 改为「先查 session 表,回退旧字段」。

**P1 — 设备主表(解决冷门设备扩展与 BLE 元数据)**

```sql
CREATE TABLE `device` (
  `id`            BIGINT AUTO_INCREMENT PRIMARY KEY,
  `user_id`       INT          NOT NULL,
  `platform`      VARCHAR(32)  NOT NULL COMMENT '厂商/协议族',
  `device_key`    VARCHAR(64)  NOT NULL COMMENT '对外稳定标识',
  `device_name`   VARCHAR(100) DEFAULT NULL,
  `model`         VARCHAR(64)  DEFAULT NULL COMMENT '型号,如 XMTZC05HM',
  `conn_type`     VARCHAR(16)  NOT NULL DEFAULT 'cloud' COMMENT 'cloud/ble',
  `ble_address`   VARCHAR(64)  DEFAULT NULL COMMENT 'BLE MAC',
  `ble_protocol`  VARCHAR(32)  DEFAULT NULL COMMENT '协议版本/解析器标识',
  `capabilities`  TEXT         DEFAULT NULL COMMENT 'JSON: 支持的能力清单',
  `firmware`      VARCHAR(64)  DEFAULT NULL,
  `online_status` VARCHAR(16)  DEFAULT NULL,
  `last_seen_at`  BIGINT       DEFAULT NULL,
  `is_active`     TINYINT(1)   NOT NULL DEFAULT 1,
  `created_at`    BIGINT       NOT NULL,
  `updated_at`    BIGINT       NOT NULL,
  UNIQUE KEY `uk_user_device` (`user_id`, `device_key`),
  INDEX `idx_user_active` (`user_id`, `is_active`),
  INDEX `idx_ble` (`ble_address`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='设备主表';
```
- `systemconfig` 退化为**纯凭据存储**(account/password/token/ble_address),设备身份迁到 `device`
- `capabilities` 用 JSON 表达「可否 BLE 控制 / 可否被动广播 / 支持的指令集」→ 多端降级逻辑变为数据驱动

**P2 — 短信验证码表(仅当 Web 需要「一键取号」时)**

```sql
CREATE TABLE `sms_verification_code` (
  `id`         BIGINT AUTO_INCREMENT PRIMARY KEY,
  `phone`      VARCHAR(20)  NOT NULL,
  `code_hash`  VARCHAR(64)  NOT NULL COMMENT '不存明文',
  `scene`      VARCHAR(32)  NOT NULL COMMENT 'login/bind/reset',
  `attempts`   INT          NOT NULL DEFAULT 0,
  `used_at`    BIGINT       DEFAULT NULL,
  `expires_at` BIGINT       NOT NULL,
  `created_at` BIGINT       NOT NULL,
  INDEX `idx_phone_scene` (`phone`, `scene`, `expires_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='短信验证码';
```

**P3(可选,长期)— 多身份表**

`user_auth_identity(user_id, identity_type, identifier, verified_at)`:`identity_type ∈ phone/wechat_openid/wechat_unionid/apple/email`。把 `user.openid`/`unionid` 迁出,真正实现「一个账号多端多身份」。当前 6 表结构下**可不做**,属长期演进。

### 6.2 后端最小改动清单

| # | 改动 | 位置 | 必要性 |
|---|---|---|---|
| 1 | 新增 `POST /api/auth/login`(手机号+密码,无需 code) | main.py(auth 段) | **必须** |
| 2 | `get_current_user` 改为多会话查询 | main.py:695 | **必须** |
| 3 | 登录处写入 `user_session` 而非覆盖 `user.token_hash` | main.py:2016/2085/2190 | **必须** |
| 4 | CORS 由 `*` 收紧为白名单 | main.py:280 | 建议 |
| 5 | 响应增加 `client_type`,区分端行为 | 各登录响应模型 | 建议 |
| 6 | `device_cache` 聚合键由 `platform` 改为 `device_key` | device_cache.py:94 | 伴随 P1 |

> 第 1–3 项是**任何方案都无法回避**的最小集;其余为优化项。用户「尽量不改后端」的诉求在业务接口层**完全可以满足**,仅在认证层必须开口子。

### 6.3 前端改造要点

- **可 100% 复用**:`ble_scale.js` 协议解析层、`api.js` 业务接口层(把 `wx.request` 换成 `fetch` 即可)
- **需要新增**:`transport/web_ble_bridge.js`(`navigator.bluetooth` 实现),与现有 `BLEBridge` 同接口签名
- **建议抽象**:定义统一 `BLEBridge` 契约,运行时按环境注入(`wechat_ble_bridge` / `web_ble_bridge`),业务层无感
- **能力探测**:入口处检测 `navigator.bluetooth` 与 UA,提前降级而非点击后报错

---

## 七、待确认事项(需产品侧决策)

1. **目标用户是否含 iPhone?** 若是 → 方案 B(纯 Web 取代)在蓝牙上不可行,建议方案 A。
2. **BLE 是核心功能还是辅助功能?** 若为核心 → 小程序短期无法退场。
3. **是否需要「一键获取手机号」?** 若仅手动输入 → 零改造;若需要 → Web 侧需接短信服务商(含成本与合规)。
4. **「最终取代小程序」是否包含 BLE 场景?** 这是决定架构走向的单一最关键问题。
5. 浮窗方案的实际诉求:若只为「切后台不掉线」,则**非 BLE 场景**的浮窗体验当前即可达成。

---

## 八、附:核验方法与证据

| 结论 | 核验方式 |
|---|---|
| 全库 6 表、无设备表 | 直读 `database/schema_mysql.sql` + `models.py` |
| 库名 `auto_home` | `db.py:30`;并直连 MySQL(127.0.0.1:46399)执行 `SHOW DATABASES` 佐证 |
| Token 单会话 | `main.py:716-724`(校验)+ `2016/2085/2190`(覆盖写入)+ `uk_token_hash` UNIQUE |
| Web 登录缺失 | `main.py:1853-1888`(code 必填且无条件调用 `wx_code2session`) |
| BLE 判定依赖 `ble_address` | `device_cache.py:20/114`;`ScaleBindRequest`(main.py:2216) |
| 同平台设备覆盖 | `device_cache.py:94`(聚合键 `plat`) |
| 体脂秤依赖被动广播 | `app.js:359-410` |
| Web Bluetooth 平台边界 | caniuse(2026-09)+ 多来源交叉核验(微信内置浏览器不支持、iOS 全域不支持) |
| 浮窗支持第三方网页、上限 5 | 微信官方功能说明(2025-04 更新)+ 多方实测 |
