/**
 * 统一错误处理中心
 * ------------------------------------------------------------
 * 收敛各页重复的 503（服务未配置）/ 网络错误 / 401 处理逻辑。
 *
 * 用法：
 *   const errorHandler = require('../../services/errorHandler.js');
 *   cloudRequest.callContainer({ ... })
 *     .catch(err => errorHandler.handle(err, {
 *       toastMsg: '投喂失败',
 *       configContent: 'CloudPets 喂食器功能需要配置账号密码\n\n请在首页完成初始配置',
 *     }));
 *
 * 返回 true 表示错误已被本中心处理（如弹窗引导配置），调用方无需再处理。
 */
function isNetworkError(err) {
  if (!err) return true;
  if (err.code === -1) return true;
  if (err.errMsg && /fail|timeout/i.test(err.errMsg)) return true;
  if (err.statusCode === undefined && err.message === undefined) return true;
  return false;
}

/**
 * @param {Object} err 错误对象（cloud_request 抛出的 {statusCode, message, data} 或通用 Error）
 * @param {Object} [options]
 * @param {string} [options.toastMsg] 非 503/401 时的兜底提示文案
 * @param {string} [options.configContent] 503 弹窗的详细说明
 * @param {Function} [options.onConfigMissing] 503 点击"去配置"后的回调（默认 reLaunch 首页）
 * @param {Function} [options.onUnauthorized] 401 后的回调
 * @returns {boolean} 是否已处理
 */
function handle(err, options) {
  const opts = options || {};
  const statusCode = err && err.statusCode;
  const configContent = opts.configContent || '该功能需要先在首页完成平台账号配置';
  const toastMsg = opts.toastMsg || '操作失败，请稍后重试';

  if (statusCode === 503) {
    wx.showModal({
      title: '服务未配置',
      content: configContent,
      showCancel: true,
      cancelText: '取消',
      confirmText: '去配置',
      success: (res) => {
        if (res.confirm) {
          if (typeof opts.onConfigMissing === 'function') {
            opts.onConfigMissing();
          } else {
            wx.reLaunch({ url: '/pages/index/index' });
          }
        }
      },
    });
    return true;
  }

  if (statusCode === 401) {
    wx.showToast({ title: '登录已失效，请重新登录', icon: 'none' });
    if (typeof opts.onUnauthorized === 'function') opts.onUnauthorized();
    return true;
  }

  const msg = isNetworkError(err)
    ? '网络错误，请检查网络'
    : (err && err.message) || toastMsg;
  wx.showToast({ title: msg, icon: 'none' });
  return false;
}

module.exports = { handle, isNetworkError };
