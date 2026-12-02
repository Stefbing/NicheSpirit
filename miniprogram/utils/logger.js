/**
 * 统一日志器 (Logger)
 * ----------------------------------------
 * 分级：debug / info / warn / error
 *
 * 生产环境自动降级：
 *   通过 wx.getAccountInfoSync().miniProgram.envVersion === 'release' 判定生产环境，
 *   此时仅保留 warn / error，屏蔽 debug / info，避免生产控制台噪音与潜在敏感信息泄露。
 *   开发 / 体验版则全量输出，便于调试。
 *
 * 用法：
 *   const logger = require('../../utils/logger');
 *   logger.debug('token 刷新中', token);
 *   logger.warn('401，触发静默刷新');
 *   logger.error('请求失败', err);
 */

const PREFIX = '[NicheSpirit]';

let IS_PROD = false;
try {
  const accountInfo = wx.getAccountInfoSync();
  const envVersion =
    accountInfo && accountInfo.miniProgram && accountInfo.miniProgram.envVersion;
  IS_PROD = envVersion === 'release';
} catch (e) {
  // 获取失败则按开发环境处理（全量输出）
  IS_PROD = false;
}

const logger = {
  /** 当前是否处于生产降级模式 */
  get isProd() {
    return IS_PROD;
  },

  /**
   * 调试日志（开发/体验版输出，生产屏蔽）
   */
  debug(...args) {
    if (IS_PROD) return;
    console.log(PREFIX, ...args);
  },

  /**
   * 信息日志（开发/体验版输出，生产屏蔽）
   */
  info(...args) {
    if (IS_PROD) return;
    console.log(PREFIX, ...args);
  },

  /**
   * 警告日志（始终输出，属需关注的提醒）
   */
  warn(...args) {
    console.warn(PREFIX, ...args);
  },

  /**
   * 错误日志（始终输出）
   */
  error(...args) {
    console.error(PREFIX, ...args);
  },

  /**
   * 重要里程碑（始终输出，如关键流程节点）
   */
  always(...args) {
    console.log(PREFIX, ...args);
  },
};

module.exports = logger;
