/**
 * 统一API服务层 - 所有后端API调用的集中管理
 *
 * 【优势】
 * 1. 集中管理所有API端点（避免散落在各个页面）
 * 2. 统一错误处理和加载状态（配合 services/errorHandler.js）
 * 3. 统一日志（utils/logger.js，生产环境自动降级）
 * 4. 便于API版本管理和迁移
 *
 * 【使用方式】
 * import api from '../../services/api.js';
 *
 * // 获取Dashboard数据
 * const data = await api.dashboard.get(forceRefresh);
 *
 * // 接受分享
 * const result = await api.share.accept(token);
 */

const cloudRequest = require('../utils/cloud_request.js');
const logger = require('../utils/logger.js');

// ============================================================================
// 基础配置
// ============================================================================

const DEFAULT_TIMEOUT = 20000;

// ============================================================================
// 通用请求封装
// ============================================================================

/**
 * 通用GET请求
 * @param {string} path - API路径
 * @param {Object} params - 查询参数
 * @param {Object} options - 额外选项（timeout, retries等）
 * @returns {Promise<any>}
 */
function get(path, params = {}, options = {}) {
  const queryString = Object.keys(params).length > 0
    ? '?' + Object.entries(params).map(([k, v]) => `${encodeURIComponent(k)}=${encodeURIComponent(v)}`).join('&')
    : '';

  return cloudRequest.callContainer({
    path: `${path}${queryString}`,
    method: 'GET',
    data: {},
    timeout: options.timeout || DEFAULT_TIMEOUT,
    retries: options.retries,
  });
}

/**
 * 通用POST请求
 * @param {string} path - API路径
 * @param {Object} data - 请求体
 * @param {Object} options - 额外选项
 * @returns {Promise<any>}
 */
function post(path, data = {}, options = {}) {
  return cloudRequest.callContainer({
    path: path,
    method: 'POST',
    data: data,
    timeout: options.timeout || DEFAULT_TIMEOUT,
    retries: options.retries,
  });
}

/**
 * 通用PUT请求
 * @param {string} path - API路径
 * @param {Object} data - 请求体
 * @param {Object} options - 额外选项
 * @returns {Promise<any>}
 */
function put(path, data = {}, options = {}) {
  return cloudRequest.callContainer({
    path: path,
    method: 'PUT',
    data: data,
    timeout: options.timeout || DEFAULT_TIMEOUT,
    retries: options.retries,
  });
}

/**
 * 通用DELETE请求
 * @param {string} path - API路径
 * @param {Object} options - 额外选项
 * @returns {Promise<any>}
 */
function del(path, options = {}) {
  return cloudRequest.callContainer({
    path: path,
    method: 'DELETE',
    data: {},
    timeout: options.timeout || DEFAULT_TIMEOUT,
    retries: options.retries,
  });
}

/**
 * 追加 user_id 查询参数
 * 真实后端以 user_id 识别用户（token 鉴权），页面此前均在路径上拼 ?user_id=。
 * 统一在此处理，避免各页散落拼串。
 * @param {string} path
 * @param {string|number} [userId]
 * @returns {string}
 */
function withUser(path, userId) {
  if (userId === undefined || userId === null || userId === '') return path;
  const sep = path.includes('?') ? '&' : '?';
  return `${path}${sep}user_id=${encodeURIComponent(userId)}`;
}

// ============================================================================
// Dashboard API
// ============================================================================

const dashboardAPI = {
  /**
   * 获取Dashboard数据
   * @param {boolean} forceRefresh - 是否强制刷新缓存
   * @returns {Promise<Object>} Dashboard数据
   */
  async get(forceRefresh = false) {
    logger.debug('[API] Dashboard.get', { forceRefresh });
    const startTime = Date.now();
    try {
      const data = await get('/api/dashboard/data', { force_refresh: forceRefresh });
      logger.debug(`[API] Dashboard.get ✓ ${Date.now() - startTime}ms`);
      return data;
    } catch (err) {
      logger.error(`[API] Dashboard.get ✗ ${Date.now() - startTime}ms`, err);
      throw err;
    }
  },
};

// ============================================================================
// 认证 API
// ============================================================================

const authAPI = {
  /**
   * 微信静默登录（code 换 token）
   * @param {string} code - wx.login 返回的 code
   * @returns {Promise<Object>} 登录结果（含 user 信息）
   */
  async silentLogin(code) {
    logger.debug('[API] Auth.silentLogin');
    return await post('/api/auth/silent-login', { code });
  },

  /**
   * 绑定账号并登录（手机号/设备账号）
   * @param {Object} data - {account, password, code, force_bind?, skip_bind?}
   * @returns {Promise<Object>}
   */
  async bind(data) {
    logger.debug('[API] Auth.bind', { account: data.account });
    return await post('/api/auth/bind', data);
  },

  /**
   * 检查手机号是否已注册
   * @param {string} phone - 手机号
   * @returns {Promise<Object>} {exists}
   */
  async checkPhone(phone) {
    logger.debug('[API] Auth.checkPhone', { phone });
    return await get('/api/auth/check-phone', { phone });
  },

  /**
   * 修改密码
   * @param {string|number} userId - 用户ID（冗余，后端以 token 识别用户）
   * @param {string} password - 新密码
   * @returns {Promise<Object>}
   */
  async changePassword(userId, password) {
    logger.debug('[API] Auth.changePassword', { userId });
    return await post('/api/auth/change-password', { user_id: userId, password });
  },

  /**
   * 注销账号
   * @param {string|number} userId - 用户ID（冗余，后端以 token 识别用户）
   * @returns {Promise<Object>}
   */
  async deleteAccount(userId) {
    logger.debug('[API] Auth.deleteAccount', { userId });
    return await post('/api/auth/delete-account', { user_id: userId });
  },
};

// ============================================================================
// 分享 API
// ============================================================================

const shareAPI = {
  /**
   * 创建分享
   * @param {string[]} deviceKeys - 设备Keys列表
   * @param {string|number} [fromUserId] - 分享者用户ID
   * @returns {Promise<Object>} {share_id, share_token, share_link}
   */
  async create(deviceKeys, fromUserId) {
    logger.debug('[API] Share.create', { deviceKeys, fromUserId });
    const data = { device_keys: deviceKeys };
    if (fromUserId !== undefined && fromUserId !== null) {
      data.from_user_id = fromUserId;
    }
    return await post('/api/share/create', data);
  },

  /**
   * 接受分享
   * @param {string} shareToken - 分享Token
   * @returns {Promise<Object>} {success, message, configured}
   */
  async accept(shareToken) {
    logger.debug('[API] Share.accept', { shareToken });
    return await post('/api/share/accept', {
      share_token: shareToken,
    });
  },

  /**
   * 获取分享管理列表（我发出的分享）
   * @returns {Promise<Object>} {shares}
   */
  async getManageList() {
    logger.debug('[API] Share.getManageList');
    return await get('/api/share/manage-list');
  },

  /**
   * 撤销分享
   * @param {number} shareId - 分享ID
   * @returns {Promise<Object>} {success, message}
   */
  async revoke(shareId) {
    logger.debug('[API] Share.revoke', { shareId });
    // 后端 revoke_share(share_id: int) 为裸查询参数，必须从 URL query 传递，而非 body
    return await post(`/api/share/revoke?share_id=${shareId}`);
  },

  /**
   * 更新分享有效期
   * @param {number} shareId - 分享ID
   * @param {number} expireHours - 有效期（小时）
   * @returns {Promise<Object>} {success, message, expires_at}
   */
  async updateExpiry(shareId, expireHours) {
    logger.debug('[API] Share.updateExpiry', { shareId, expireHours });
    return await post('/api/share/update-expiry', {
      share_id: shareId,
      expire_hours: expireHours,
    });
  },

  /**
   * 通过分享者ID查询待接受分享
   * @param {number} fromUserId - 分享者用户ID
   * @returns {Promise<Object>} {found, share}
   */
  async getPendingFromUser(fromUserId) {
    logger.debug('[API] Share.getPendingFromUser', { fromUserId });
    return await get('/api/share/pending-from-user', {
      from_user_id: fromUserId,
    });
  },
};

// ============================================================================
// PetKit API（猫厕所）
// ============================================================================

const petkitAPI = {
  /**
   * 获取设备统计
   * 注意：真实后端以 user_id 识别（/api/petkit/devices-stats?user_id=），并非 device_id
   * @param {string|number} userId - 用户ID
   * @returns {Promise<Object>} 统计数据
   */
  async getStats(userId) {
    logger.debug('[API] PetKit.getStats', { userId });
    return await get(withUser('/api/petkit/devices-stats', userId));
  },

  /**
   * 立即清理猫砂盆
   * @param {string|number} userId - 用户ID
   * @returns {Promise<Object>}
   */
  async clean(userId) {
    logger.debug('[API] PetKit.clean', { userId });
    return await post(withUser('/api/petkit/clean', userId), {});
  },
};

// ============================================================================
// CloudPets API（云宠喂食器）
// ============================================================================

const cloudpetsAPI = {
  /**
   * 获取今日投喂记录
   * @param {string|number} userId - 用户ID
   * @returns {Promise<Object>} {result: number, detail: Array}
   */
  async getServingsToday(userId) {
    logger.debug('[API] CloudPets.getServingsToday', { userId });
    return await get(withUser('/api/cloudpets/servings_today', userId));
  },

  /**
   * 获取喂食计划列表
   * @param {string|number} userId - 用户ID
   * @returns {Promise<Array>} 喂食计划列表
   */
  async getFeedingPlans(userId) {
    logger.debug('[API] CloudPets.getFeedingPlans', { userId });
    return await get(withUser('/api/cloudpets/plans', userId));
  },

  /**
   * 新增喂食计划
   * @param {string|number} userId - 用户ID
   * @param {Object} plan - 计划对象 {time, amount, enabled, weekdays}
   * @returns {Promise<Object>}
   */
  async createPlan(userId, plan) {
    logger.debug('[API] CloudPets.createPlan', { userId });
    return await post(withUser('/api/cloudpets/plans', userId), plan);
  },

  /**
   * 更新喂食计划（启用/禁用、改时间等）
   * @param {number|string} planId - 计划ID
   * @param {string|number} userId - 用户ID
   * @param {Object} plan - 计划对象
   * @returns {Promise<Object>}
   */
  async updatePlan(planId, userId, plan) {
    logger.debug('[API] CloudPets.updatePlan', { planId, userId });
    return await put(withUser(`/api/cloudpets/plans/${planId}`, userId), plan);
  },

  /**
   * 删除喂食计划
   * @param {number|string} planId - 计划ID
   * @param {string|number} userId - 用户ID
   * @returns {Promise<Object>}
   */
  async deletePlan(planId, userId) {
    logger.debug('[API] CloudPets.deletePlan', { planId, userId });
    return await del(withUser(`/api/cloudpets/plans/${planId}`, userId));
  },

  /**
   * 手动投喂
   * @param {string|number} userId - 用户ID
   * @param {number} amount - 投喂份量
   * @returns {Promise<Object>}
   */
  async feedNow(userId, amount) {
    logger.debug('[API] CloudPets.feedNow', { userId, amount });
    return await post(withUser('/api/cloudpets/feed', userId), { amount });
  },

  /**
   * 获取喂食器联网状态
   * @param {string|number} userId - 用户ID
   * @returns {Promise<Object>}
   */
  async getFeederStatus(userId) {
    logger.debug('[API] CloudPets.getFeederStatus', { userId });
    return await get(withUser('/api/cloudpets/feeder/status', userId));
  },
};

// ============================================================================
// 体脂秤 API（小米）
// ============================================================================

const scaleAPI = {
  /**
   * 获取家庭成员列表
   * 后端返回 {code, data} 或直接数组，调用方自行判断
   * @param {string|number} userId - 用户ID
   * @returns {Promise<Object|Array>}
   */
  async getMembers(userId) {
    logger.debug('[API] Scale.getMembers', { userId });
    return await get(withUser('/api/scale/members', userId));
  },

  /**
   * 保存体重记录
   * @param {number} memberId - 家庭成员ID
   * @param {number} weight - 体重（kg）
   * @param {number|null} impedance - 阻抗（可选）
   * @param {Object} additionalData - 额外数据（bmi, body_fat等）
   * @returns {Promise<Object>}
   */
  async saveRecord(memberId, weight, impedance = null, additionalData = {}) {
    logger.debug('[API] Scale.saveRecord', { memberId, weight });
    return await post('/api/scale/measurements', {
      member_id: memberId,
      weight: weight,
      impedance: impedance,
      ...additionalData,
    });
  },

};

// ============================================================================
// （已移除）以下方法曾被声明但后端无对应端点，属死代码，已于联调阶段删除：
//   - auth.login / auth.register        → 后端实际为 /api/auth/bind、/api/auth/silent-login
//   - petkit.control                    → 后端无 /api/petkit/control
//   - scale.getRecords / getTodayStats  → 后端无 /api/scale/records、/api/scale/today-stats
//   - dashboard.getCacheStats / invalidateCache → 后端无 /api/admin/cache/*
//   - config.* (savePlatformConfig 等)  → 后端 /api/config/* 已废弃，前端用 /api/system/config
// 如需复用，请先与后端确认真实路由后再加回。
// ============================================================================

// ============================================================================
// 家庭成员 API（family-members，与体脂秤成员共表）
// ============================================================================

const familyMembersAPI = {
  /**
   * 更新家庭成员
   * @param {number|string} memberId - 成员ID
   * @param {string|number} userId - 用户ID
   * @param {Object} data - 成员字段
   * @returns {Promise<Object>}
   */
  async update(memberId, userId, data) {
    logger.debug('[API] FamilyMembers.update', { memberId, userId });
    return await put(withUser(`/api/family-members/${memberId}`, userId), data);
  },

  /**
   * 新增家庭成员
   * @param {string|number} userId - 用户ID
   * @param {Object} data - 成员字段
   * @returns {Promise<Object>}
   */
  async create(userId, data) {
    logger.debug('[API] FamilyMembers.create', { userId });
    return await post(withUser('/api/family-members', userId), data);
  },

  /**
   * 获取家庭成员列表
   * @param {string|number} userId - 用户ID
   * @returns {Promise<Array>} 成员列表
   */
  async list(userId) {
    logger.debug('[API] FamilyMembers.list', { userId });
    return await get(withUser('/api/family-members', userId));
  },

  /**
   * 删除家庭成员
   * @param {number|string} memberId - 成员ID
   * @param {string|number} userId - 用户ID
   * @returns {Promise<Object>}
   */
  async remove(memberId, userId) {
    logger.debug('[API] FamilyMembers.remove', { memberId, userId });
    return await del(withUser(`/api/family-members/${memberId}`, userId));
  },
};

// ============================================================================
// 系统配置 API
// ============================================================================

// 【联调移除】configAPI 曾指向 /api/config/*，后端已废弃该组端点（前端 config 页改用
// /api/system/config）。configAPI 无任何调用方，属死代码，已于联调阶段删除。

// ============================================================================
// 设备 API（设备管理：新增/删除/体脂秤绑定）
// ============================================================================

const devicesAPI = {
  /**
   * 添加设备
   * @param {string|number} userId - 用户ID
   * @param {Object} data - {device_type, platform, account, password}
   * @returns {Promise<Object>}
   */
  async add(userId, data) {
    logger.debug('[API] Devices.add', { userId, deviceType: data.device_type });
    return await post(withUser('/api/devices/add', userId), data);
  },

  /**
   * 删除设备
   * @param {string|number} userId - 用户ID
   * @param {string} deviceKey - 设备Key
   * @returns {Promise<Object>}
   */
  async remove(userId, deviceKey) {
    logger.debug('[API] Devices.remove', { userId, deviceKey });
    return await del(withUser(`/api/devices/${deviceKey}`, userId));
  },

  /**
   * 绑定体脂秤（蓝牙设备）
   * @param {string|number} userId - 用户ID
   * @param {Object} data - {device_id, device_name}
   * @returns {Promise<Object>}
   */
  async bindScale(userId, data) {
    logger.debug('[API] Devices.bindScale', { userId, deviceId: data.device_id });
    return await post(withUser('/api/devices/scale/bind', userId), data);
  },

  /**
   * 查询已绑定的体脂秤设备ID
   * @param {string|number} userId - 用户ID
   * @returns {Promise<Object>} {bound, device_id}
   */
  async getBoundScale(userId) {
    logger.debug('[API] Devices.getBoundScale', { userId });
    return await get(withUser('/api/devices/scale/bound', userId));
  },
};

// ============================================================================
// 系统配置 API（/api/system/config，注意非废弃的 /api/config/*）
// ============================================================================

const systemAPI = {
  /**
   * 获取系统配置（账号密码已脱敏）
   * @returns {Promise<Object>} {cloudpets_account, cloudpets_password, petkit_account, petkit_password}
   */
  async getConfig() {
    logger.debug('[API] System.getConfig');
    return await get('/api/system/config');
  },

  /**
   * 保存平台配置（账号密码）
   * @param {Object} data - {platform, account, password}
   * @returns {Promise<Object>}
   */
  async saveConfig(data) {
    logger.debug('[API] System.saveConfig', { platform: data.platform });
    return await post('/api/system/config', data);
  },
};

// ============================================================================
// 导出统一API对象
// ============================================================================

module.exports = {
  // 各模块API
  dashboard: dashboardAPI,
  auth: authAPI,
  share: shareAPI,
  petkit: petkitAPI,
  cloudpets: cloudpetsAPI,
  scale: scaleAPI,
  familyMembers: familyMembersAPI,
  devices: devicesAPI,
  system: systemAPI,
};
