/**
 * 设备卡片组件 (device-card)
 * ----------------------------------------
 * 统一的设备卡片展示组件，抽离自首页三套内联卡片（喂食机 / 猫厕所 / 体脂秤），
 * 提升组件复用率与可维护性（P0 架构优化）。
 *
 * 通过 properties 接收数据，事件向上抛出：
 *   - bind:cardtap   点击卡片（页面据此跳转对应详情页）
 *   - bind:longpress 长按（页面据此弹出设备操作菜单）
 *
 * 样式：根节点 .device-card 及通用类来自全局设计系统（app.wxss @import common.wxss），
 *       通过 styleIsolation: 'apply-shared' 使其生效；卡片内部统计类在本组件 wxss 内。
 */
Component({
  options: {
    styleIsolation: 'apply-shared',
    multipleSlots: false,
  },

  properties: {
    /** 设备类型：feeder / litterbox / scale */
    type: { type: String, value: '' },
    /** 设备展示名 */
    name: { type: String, value: '' },
    /** 状态文案：在线 / 离线 / 扫描中 / 待配置 */
    statusText: { type: String, value: '' },
    /** 状态点类型：online / offline / scanning（驱动状态点配色与动画） */
    statusType: { type: String, value: 'offline' },
    /** 统计指标数组：[{ value, unit, label }]，空数组时展示「暂无数据」 */
    stats: { type: Array, value: [] },
    /** 设备唯一键（供事件回传定位） */
    deviceKey: { type: String, value: '' },
    /** 是否共享设备（预留，可用于角标） */
    shared: { type: Boolean, value: false },
  },

  data: {
    iconMap: { feeder: '🍖', litterbox: '🚽', scale: '⚖️' },
  },

  methods: {
    onCardTap() {
      this.triggerEvent('cardtap', {
        deviceKey: this.data.deviceKey,
        type: this.data.type,
        name: this.data.name,
      });
    },

    onLongPress() {
      this.triggerEvent('longpress', {
        deviceKey: this.data.deviceKey,
        type: this.data.type,
        name: this.data.name,
      });
    },
  },
});
