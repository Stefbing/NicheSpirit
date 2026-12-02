# 微信小程序（NicheSpirit）架构优化分析

> 范围：性能 / UI·UX / 架构 三维度瓶颈分析 + 具体优化方案
> 分析对象：`miniprogram/` 全部 41 个源文件（12 js / 12 json / 9 wxss / 8 wxml + app.* + utils + services）
> 结论先行：**包体积（511K）远未触顶，瓶颈不在体积，而在「渲染冗余 + 设计系统分裂 + 请求/状态层未收敛」**。

---

## 一、现状快照

### 已有亮点（先肯定，避免误删）
| 项 | 现状 | 评价 |
|---|---|---|
| 分包/懒加载 | `app.json` 已设 `lazyCodeLoading: "requiredComponents"` | 正确，但当前无自定义组件，未真正生效 |
| 网络层 | `utils/cloud_request.js` 已含超时保护、退避重试、**401 单飞无感刷新** | 生产级，是架构里最成熟的部分 |
| 缓存策略 | 已重构为「后端 Redis 统一缓存」，前端不落本地缓存 | 方向正确 |
| BLE 数据流 | `app.js` 发布-订阅 + 数据去重 + 时间同步防重 | 思路清晰 |
| 设计动画 | `app.wxss` 已定义统一 keyframes（fadeIn/modalUp/pulse…） | 基础好，但未形成「通用类」体系 |

### 体量评估
- 主包源码编译后约 **400KB / 511K 磁盘**，7 个页面，无 tabBar（自绘头部）。
- **结论**：包大小不是当前瓶颈，**无需立即分包**；但 `scale.wxss(1620行)`、`index.wxss(1025行)`、`login.wxss(646行)` 等单文件过大，提示「样式未复用」。

---

## 二、瓶颈分析（按维度，含根因）

### 🔴 性能

**P-1｜首页 5s 定时器全量 setData（最高优先级）**
- 现象：`index.js` 的 `registerDeviceStatusListener()` 在 `onShow` 启动 `setInterval(checkCurrentDeviceStatus, 5000)`；`checkCurrentDeviceStatus` 对每个 `healthDevices` 成员 `.map()` 生成全新对象数组并 `setData({ healthDevices })`。
- 根因：**无变更检测**——即使 `connectionStatus` 没变，每 5 秒也重建整个设备数组并触发全列表重渲染。
- 影响：体脂秤卡片每 5s 整列重绘，在中低端安卓上造成可见卡顿、浪费渲染线程。

**P-2｜`fetchDashboardData` 每次整体重算 + 二级页返回强制全量刷新**
- 现象：`loadUserDevices` 收到后端聚合大对象后，前端重新派生 `userDevices/petDevices/healthDevices` 三个数组一次性 `setData`；`onShow` 检测「从二级页返回」即 `loadUserDevices(true)` 强制刷新。
- 根因：前端每次都重新构建全部派生数据，无「数据未变则跳过 setData」的 diff；返回即强刷策略过于激进。
- 影响：返回首页时整页白屏感 + 一次大 setData。

**P-3｜首屏无骨架屏 / 无即时渲染**
- 现象：`index` 在 dashboard 返回前只显示头部，列表区域空白；`feeder` 有骨架屏，但首页没有。
- 根因：未利用「globalData 缓存上次的设备列表」做首屏即时渲染，再静默刷新。
- 影响：首屏可感知时间偏长。

**P-4｜scale 页 BLE 高频 setData 携带 weightHistory 全量**
- 现象：`handleScaleData` 每次广播（扫描间隔 300ms）都 `setData` 包含 `weightHistory`（最多 10 项）的完整对象。
- 根因：实时体重显示必需，但 `weightHistory` 数组每次整体序列化跨桥。
- 影响：可接受，但建议对 `weightHistory` 单独节流/局部更新。

**P-5｜日志泛滥（生产无开关）**
- 现象：`cloud_request` 每个请求打印 URL+耗时；`app.js`/`index.js` 大量 `console.log`。
- 根因：无日志级别与生产开关。
- 影响：真机性能损耗小，但污染日志、泄漏信息、不利排障。

**P-6｜缺分页/懒加载范式**
- 现象：`settings` 分享列表、未来测量历史均为一次性全量拉取；无 `scroll-view` 触底加载范式。
- 根因：当前数据量小未暴露，但**架构层面缺少可复用范式**。

---

### 🟠 UI / UX

**U-1｜设计系统跨 8 个 wxss 重复定义（核心问题）**
- 现象：`.modal-mask / .modal-box / .submit-btn / .form-input / .device-card` 等通用类在 `index / feeder / scale / login / settings / litterbox / config / privacy` 各自重写一份（grep 实测每个 wxss 都含 `.modal-mask`）。而 `app.wxss` **只放了动画 keyframes，未承载通用类**。
- 根因：小程序「页面 wxss 仅作用于本页」，通用类必须进 `app.wxss` 才能全局复用；当前 app.wxss 未做这件事，导致各页「各自为政」。
- 影响：**视觉/交互不一致风险**（如 `.modal-box` 宽 600rpx 在不同页可能漂移），且任何设计调整要改 8 处。

**U-2｜跨页复用类名实际失效**
- 现象：`feeder.wxml`/`scale.wxml` 使用 `class="submit-btn"`，但样式定义在 `index.wxss`；因页面样式隔离，这些按钮**拿不到 index 的样式**，回退为原生按钮外观。
- 根因：同上（通用类未入全局）。
- 影响：部分二级页按钮样式与首页不一致，这是已存在的视觉 bug。

**U-3｜加载/空/错误三态不统一**
- 现象：`feeder` 有骨架屏；`index` 有空态；`litterbox` 仅 loading；`scale` 无；错误提示各页各自 `wx.showToast/showModal`。
- 根因：无统一状态组件与文案规范。

**U-4｜动画体系散落**
- 现象：keyframes 在 app.wxss，但具体 `transition`/`animation` 时长缓动写在各页；缓动值 `cubic-bezier(0.4,0,0.2,1)` 到处硬编码。
- 根因：动画 token 未集中。

---

### 🔵 架构

**A-1｜无 `components/` 目录，UI 大面积内联重复**
- 现象：`index.wxml` 344 行内联了 feeder/litterbox/scale **三套设备卡片模板**（用 `wx:if` 分支）+ 6 个弹窗；分享按钮逻辑在 feeder/scale/litterbox 三页各写一份。
- 根因：未抽出自定义组件。
- 影响：复用率为 0，改一处要改多页，是维护成本最大来源。

**A-2｜请求层分裂（api.js 与 cloud_request 混用）**
- 现象：页面多数直接调 `cloudRequest.callContainer({ path, method, success, fail })`（回调式，如 feeder/litterbox/scale/settings/login/config），而 `services/api.js` 虽封装了 dashboard/auth/share/… 却**很少被页面使用**；同一项目存在回调式 + async/await 两种范式。
- 根因：api.js 与底层耦合且未强制统一出口。
- 影响：错误处理无法集中，重构成本高。

**A-3｜错误处理零散、易错**
- 现象：`503 服务未配置 → reLaunch 首页` 这段逻辑在 `feeder.js` 重复 **3 次**、`litterbox.js` 1 次；`settings.js` 手动拼 `header: { Authorization: Bearer ${token} }`，而 `cloud_request` 已自动注入——**重复且一旦 token 刷新易不同步**。
- 根因：无统一错误处理器。

**A-4｜硬编码 device_key 字面量**
- 现象：`onDeviceShare` 里写死 `'cloudpets_cloudpets'`、`'xiaomi_xiaomi'`、`'petkit_petkit'`。
- 根因：应从实际设备数据派生，而非字面量。
- 影响：新增平台/改名即崩。

**A-5｜巨型页面 / 模块未拆分**
- 现象：`scale.js 1518 行`、`index.js 1255 行`、`login.js 594 行`、`app.js 871 行`。
- 根因：BIA 算法、成员管理、测量状态机、`app.js` 的 BLE/分享/仪表盘全挤在一处。
- 影响：单文件难以 review、易引入回归。

**A-6｜状态管理缺统一 store**
- 现象：`globalData` + 自定义 pub/sub 可用，但跨页 UI 状态（如设备列表）无统一可观察 store；`notifyDataUpdate(key)` 以字符串低频协调。
- 根因：未引入轻量 store。

---

## 三、具体优化方案（代码示例）

### 方案 A — 统一设计系统（低风险·高收益，先落地）
1. 新建 `styles/common.wxss`，收纳所有通用类（modal / button / form / card / 状态点 / 动画工具类）。
2. 在 `app.wxss` 顶部 `@import "../../styles/common.wxss";`（全局自动生效），保留现有 keyframes。
3. 各页 wxss **删除重复的通用类**，仅保留本页专属样式。

```css
/* styles/common.wxss（节选） */
.modal-mask{position:fixed;inset:0;background:rgba(0,0,0,.6);display:flex;align-items:center;justify-content:center;z-index:1000}
.modal-box{width:600rpx;max-width:85vw;background:#fff;border-radius:24rpx;padding:40rpx 32rpx;animation:ani-modalUp .3s cubic-bezier(.4,0,.2,1) both}
.submit-btn{width:100%;height:80rpx;font-size:30rpx;font-weight:600;color:#fff;background:linear-gradient(135deg,#3B82F6,#2563EB);border-radius:14rpx;border:none;box-shadow:0 8rpx 24rpx rgba(59,130,246,.3)}
/* …设备卡片、表单、状态点等 */
```

> 收益：U-1/U-2 一次性解决，按钮样式全站统一，`index.wxss` 可从 1025 行瘦身。

### 方案 B — 抽取 `device-card` 组件（复用核心）
新建 `components/device-card/`，用 `properties` 接收 `type/name/stats/status`，用 `slot` 放操作区，用 `bindtap`/`bindlongpress` 抛事件。

```xml
<!-- components/device-card/index.wxml（节选） -->
<view class="device-card {{type}}-card" bindlongpress="onLongPress" data-key="{{deviceKey}}">
  <view class="card-left">
    <view class="card-icon-wrapper {{type}}"><text class="card-icon">{{icon}}</text>
      <view class="status-indicator {{status}}"></view></view>
    <view class="card-info"><text class="card-name">{{name}}</text>
      <text class="status-text">{{statusText}}</text></view>
  </view>
  <slot name="stats"></slot>
  <view class="card-chevron"><text class="chevron-icon">›</text></view>
</view>
```
`index.wxml` 三套卡片合并为一个 `<device-card>`，页面从 344 行降至约 80 行；`lazyCodeLoading` 也真正生效。

### 方案 C — 首页 setData 变更检测（解 P-1/P-2）
```js
// index.js —— 仅当状态变化才局部 setData
checkCurrentDeviceStatus() {
  const app = getApp();
  const next = app.globalData.scaleConnectionStatus || 'offline';
  const scaleCards = this.data.healthDevices.filter(d => d.device_type === 'scale');
  const unchanged = scaleCards.every(d => d.connectionStatus === next);
  if (unchanged) return;                       // 关键：跳过无谓渲染
  const healthDevices = this.data.healthDevices.map(d =>
    d.device_type === 'scale' ? { ...d, connectionStatus: next } : d);
  this.setData({ healthDevices });
}
// onShow：非必要不强制刷新，按「距上次成功刷新 > N 秒」决定
```

### 方案 D — 统一请求出口 + 错误中心（解 A-2/A-3）
- 页面统一 `import api from '../../services/api.js'`，删除散落的 `cloudRequest.callContainer` 回调。
- 新增 `services/errorHandler.js`：集中处理 401（已含）、**503→引导配置**、网络超时文案、统一 toast/modal。
```js
// 各页不再写 503 那段，改为：
.catch(err => errorHandler.handle(err, { onConfigMissing: () => wx.reLaunch({url:'/pages/index/index'}) }));
```
- 删除 `settings.js` 手动 `Authorization` header（由 `cloud_request` 统一注入）。

### 方案 E — 分页/懒加载范式（解 P-6）
新增 `utils/usePagedList.js`：`loadMore()` + `scroll-view bindscrolltolower`；先在 `settings` 分享列表应用（未来测量历史复用）。

### 方案 F — 首屏骨架屏 + 即时渲染（解 P-3）
- `onLoad` 先由 `globalData._lastDevices` 即时 `setData` 渲染（无白屏），再 `loadUserDevices()` 静默校正。
- `index.wxml` 增加骨架屏分支（参考 feeder 已有实现）。

### 方案 G — 模块拆分（解 A-5）
- `utils/body_metrics.js`：搬出 `calculateBodyMetrics` 及全部 `getXxxRangeClass`。
- `core/store.js`：轻量可观察 store（设备列表/用户信息），替代散落 `globalData`。
- `app.js`：BLE 扫描/时间同步拆到 `utils/ble_manager.js`，分享处理拆到 `utils/share_handler.js`。

### 方案 H — 日志器（解 P-5）
`utils/logger.js`：`logger.debug/info/warn/error`，生产环境（`CONFIG.mode==='prod'`）自动降级，替换散落 `console.log`。

---

## 四、优先级与分期路线

| 阶段 | 内容 | 风险 | 收益 |
|---|---|---|---|
| **P0（先落地）** | A 统一设计系统 · B device-card 组件 · C 首页 setData 变更检测 · F 首屏骨架屏 · H 日志器 | 低 | 体验+一致性立竿见影，且为后续打基础 |
| **P1** | D 统一请求/错误出口 · G 模块拆分 · device-card 全站应用 · 删除硬编码 key | 中 | 可维护性大幅提升 |
| **P2（前瞻）** | E 分页范式 · subpackages（settings/privacy/config 入分包）· 虚拟列表 · 状态 store 深化 | 中 | 为规模增长兜底 |

---

## 五、预期修改文件清单（按阶段）

| 阶段 | 文件 | 改动类型 | 说明 |
|---|---|---|---|
| P0 | `styles/common.wxss`（新） | 新增 | 通用设计系统 |
| P0 | `app.wxss` | 改 | `@import common` + 保留 keyframes |
| P0 | `index/index.wxss` `feeder.wxss` `scale.wxss` `login.wxss` `settings.wxss` `litterbox.wxss` `config.wxss` `privacy.wxss` | 改 | 删除重复通用类 |
| P0 | `components/device-card/`（新，4 文件） | 新增 | 设备卡片组件 |
| P0 | `index/index.wxml` `index/index.js` | 改 | 用 device-card；setData 变更检测；骨架屏 |
| P0 | `utils/logger.js`（新） | 新增 | 分级日志 |
| P1 | `services/api.js` `services/errorHandler.js`（新） | 改/新增 | 统一出口+错误中心 |
| P1 | `feeder/feeder.js` `litterbox/litterbox.js` `scale/scale.js` `settings/settings.js` `login/login.js` `config/config.js` | 改 | 改用 api.js + errorHandler；删手动 header/硬编码 key |
| P1 | `utils/body_metrics.js`（新） `scale/scale.js` | 新增/改 | 抽 BIA 算法 |
| P1 | `utils/ble_manager.js`（新） `app.js` `utils/share_handler.js`（新） | 新增/改 | 拆 app.js |
| P2 | `utils/usePagedList.js`（新） `settings/settings.js` | 新增/改 | 分页范式 |
| P2 | `app.json` `project.config.json` | 改 | subpackages 配置 |

---

## 六、建议的第一步

建议从 **P0** 开始（低风险、高可见收益、且是 P1 的前置）。其中「统一设计系统 + device-card 组件 + 首页 setData 变更检测」三项可独立提交、互不影响。

请在确认后告知从哪一阶段/哪几项开始实现，我将按文件逐一开始改造并同步更新本表。
