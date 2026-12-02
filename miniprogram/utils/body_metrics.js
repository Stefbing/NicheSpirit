/**
 * 体脂 / 身体指标计算（纯函数，无 UI / setData 依赖）
 * ------------------------------------------------------------
 * 从 scale.js 抽取，便于独立单元测试与维护。
 * 原文件中的"成员数据缺失 → 弹编辑窗"与 setData 仍保留在页面内，
 * 本模块只负责确定性数值计算与范围分类。
 */

/**
 * 计算全部身体指标
 * @param {Object} input
 * @param {number} input.weight 体重 kg
 * @param {number} [input.impedance] 阻抗 Ω（0 表示无阻抗，用 BMI 估算）
 * @param {number} input.height 身高 cm
 * @param {number} input.age 年龄
 * @param {('male'|'female')} input.gender 性别
 * @returns {{
 *   bmi:number, bodyFat:number, water:number, muscleRate:number,
 *   muscleMass:number, protein:number, boneMass:number, visceralFat:number, bmr:number
 * }}
 */
function computeBodyMetrics({ weight, impedance = 0, height, age, gender }) {
  const isMale = gender === 'male';
  const heightCm = height;
  const heightM = height / 100;
  const bmi = weight / (heightM * heightM);

  // 2. 去脂体重 (FFM) 计算 - BIA 核心
  // 2026-06-12 更新：公式向 ZeppLife (小米米动) 靠拢
  // 校准数据：用户(68.05kg, 444Ω, 33岁, 男, 167cm)
  //   ZeppLife 体脂率 = 21.2%，反推 FFM = 53.62kg
  // 公式结构：FFM = a*(h²/R) + b*W + c*age + d
  let ffm = 0;
  if (impedance > 0) {
    const impedanceIndex = (heightCm * heightCm) / impedance;
    if (isMale) {
      // 校准后系数：体脂率结果向 ZeppLife 21.2% 靠拢
      ffm = (0.49 * impedanceIndex) + (0.20 * weight) - (0.21 * age) + 16.0;
    } else {
      // 女性系数（待更多 ZeppLife 数据校准）
      ffm = (0.49 * impedanceIndex) + (0.20 * weight) - (0.21 * age) + 12.0;
    }
  } else {
    // 无阻抗时的 BMI 估算 (Deurenberg)
    const bfp_estimate = isMale
      ? (1.20 * bmi) + (0.23 * age) - 16.2
      : (1.20 * bmi) + (0.23 * age) - 5.4;
    ffm = weight * (1 - bfp_estimate / 100);
  }

  // 3. 边界约束 (Physiological Constraints)
  // 去脂体重通常在体重的 55% - 92% 之间
  ffm = Math.max(weight * 0.55, Math.min(weight * 0.92, ffm));

  // 4. 计算体脂率 (Body Fat Percentage)
  let bodyFat = ((weight - ffm) / weight) * 100;
  // 约束体脂率范围
  bodyFat = Math.max(isMale ? 3 : 8, Math.min(isMale ? 45 : 55, bodyFat));

  // 反算最终 FFM (由于受体脂约束影响)
  const finalFFM = weight * (1 - bodyFat / 100);

  // 5. 核心指标导出

  // 【水分率】向 ZeppLife 靠拢（2026-06-12 校准）
  const waterMass = finalFFM * 0.686;
  const waterPercent = (waterMass / weight) * 100;

  // 【骨盐量】向 ZeppLife 靠拢（2026-06-12 校准）
  const boneMass = 0.0404 * weight;

  // 【肌肉量】小米定义：FFM - 骨盐量
  const muscleMass = finalFFM - boneMass;
  const musclePercent = (muscleMass / weight) * 100;

  // 【蛋白质率】向 ZeppLife 靠拢（2026-06-12 校准）
  const proteinMass = finalFFM * 0.264;
  const proteinPercent = (proteinMass / weight) * 100;

  // 【内脏脂肪等级】向 ZeppLife 靠拢（2026-06-12 校准）
  let visceralFat = isMale
    ? (bmi * 0.60) + (age * 0.15) - 8.5
    : (bmi * 0.60) + (age * 0.15) - 7.5;
  visceralFat = Math.max(1, Math.min(15, Math.round(visceralFat * 2) / 2));

  // 【基础代谢】向 ZeppLife 靠拢（2026-06-12 校准）
  const bmrCalibrate = 89;
  const bmr = isMale
    ? (10 * weight) + (6.25 * heightCm) - (5 * age) + 5 - bmrCalibrate
    : (10 * weight) + (6.25 * heightCm) - (5 * age) - 161 - bmrCalibrate;

  return {
    bmi: parseFloat(bmi.toFixed(2)),
    bodyFat: parseFloat(bodyFat.toFixed(1)),
    water: parseFloat(waterPercent.toFixed(1)),
    muscleRate: parseFloat(musclePercent.toFixed(1)),
    muscleMass: parseFloat(muscleMass.toFixed(2)),
    protein: parseFloat(proteinPercent.toFixed(1)),
    boneMass: parseFloat(boneMass.toFixed(2)),
    visceralFat,
    bmr: Math.round(bmr),
  };
}

// ======================
// 范围分类（纯函数）
// ======================

function getBmiRangeClass(bmi) {
  if (bmi < 18.5) return 'underweight';
  if (bmi < 24) return 'normal';
  if (bmi < 28) return 'overweight';
  return 'obese';
}

function getBmiRangeText(bmi) {
  if (bmi < 18.5) return '偏瘦';
  if (bmi < 24) return '正常';
  if (bmi < 28) return '偏胖';
  return '肥胖';
}

function getBodyFatRangeClass(bodyFat, isMale) {
  const min = isMale ? 10 : 18;
  const max = isMale ? 20 : 28;

  if (bodyFat < min) return 'low';
  if (bodyFat <= max) return 'normal';
  if (bodyFat <= (isMale ? 25 : 35)) return 'high';
  return 'very-high';
}

function getWaterRangeClass(water, isMale) {
  const min = isMale ? 55 : 45;
  const max = isMale ? 65 : 60;

  if (water < min) return 'low';
  if (water <= max) return 'normal';
  return 'high';
}

function getMuscleRangeClass(muscleMass, weight, isMale) {
  const musclePercent = (muscleMass / weight) * 100;
  const min = isMale ? 70 : 60;
  const max = isMale ? 89 : 79;

  if (musclePercent < min) return 'low';
  if (musclePercent <= max) return 'normal';
  return 'high';
}

function getProteinRangeClass(protein, isMale) {
  const min = isMale ? 16 : 14;
  const max = isMale ? 20 : 18;

  if (protein < min) return 'low';
  if (protein <= max) return 'normal';
  return 'high';
}

function getBmrRangeClass(bmr) {
  // BMR没有绝对的正常范围，这里只做简单判断
  // 如果BMR过低（低于1000），可能表示代谢异常
  if (bmr < 1000) return 'low';
  return 'normal';
}

function getVisceralFatRangeClass(visceralFat) {
  if (visceralFat <= 9) return 'normal';
  if (visceralFat <= 12) return 'high';
  return 'very-high';
}

function getBoneRangeClass(boneMass, isMale) {
  const min = isMale ? 2.5 : 2.0;
  const max = isMale ? 4.0 : 3.5;

  if (boneMass < min) return 'low';
  if (boneMass <= max) return 'normal';
  return 'high';
}

module.exports = {
  computeBodyMetrics,
  getBmiRangeClass,
  getBmiRangeText,
  getBodyFatRangeClass,
  getWaterRangeClass,
  getMuscleRangeClass,
  getProteinRangeClass,
  getBmrRangeClass,
  getVisceralFatRangeClass,
  getBoneRangeClass,
};
