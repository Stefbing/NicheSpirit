/**
 * 设备 Key 派生工具
 * ------------------------------------------------------------
 * 解决 A-4：消除散落在 feeder / litterbox / scale 分享逻辑中
 * 写死的 'cloudpets_cloudpets' / 'petkit_petkit' / 'xiaomi_xiaomi' 字面量。
 *
 * 后端设备 key 约定为 `${platform}_${platform}`，集中在此处管理，
 * 平台改名/新增只需改这里。后续更理想的做法是从设备数据直接派生，
 * 但当前分享入口缺少 device_key 入参，先集中常量作为安全过渡。
 */
const PLATFORM_KEYS = {
  cloudpets: 'cloudpets_cloudpets',
  petkit: 'petkit_petkit',
  xiaomi: 'xiaomi_xiaomi',
};

/**
 * 根据平台名返回设备 key
 * @param {string} platform - 'cloudpets' | 'petkit' | 'xiaomi'
 * @returns {string}
 */
function deviceKeyFor(platform) {
  return PLATFORM_KEYS[platform] || `${platform}_${platform}`;
}

module.exports = { PLATFORM_KEYS, deviceKeyFor };
