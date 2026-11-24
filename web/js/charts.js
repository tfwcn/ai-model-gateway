/**
 * 折线图与柱状图：只依赖 canvas，不引入任何图表库
 *
 * 图表只吃「已排序的桶 + 数值」，视图层负责把接口数据整理成这个形状。
 */

const PADDING = { top: 14, right: 12, bottom: 22, left: 48 };
// 右侧刻度轴要额外留宽，否则 "1.2k" 这类标签会贴到画布外
const RIGHT_AXIS_WIDTH = 56;

function setup(canvas) {
  const ratio = window.devicePixelRatio || 1;
  const width = canvas.clientWidth || 600;
  const height = canvas.clientHeight || 200;
  canvas.width = Math.round(width * ratio);
  canvas.height = Math.round(height * ratio);

  const ctx = canvas.getContext("2d");
  ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
  ctx.clearRect(0, 0, width, height);
  ctx.font = "11px system-ui, sans-serif";
  return { ctx, width, height };
}

// 注意：getComputedStyle 只接受元素，传 canvas 的 2d 上下文会抛 TypeError
function colors(canvas) {
  const style = getComputedStyle(canvas);
  return {
    line: style.getPropertyValue("--line") || "#d8dce3",
    ink: style.getPropertyValue("--muted") || "#6b7280",
    accent: style.getPropertyValue("--accent") || "#2f6feb",
    warn: style.getPropertyValue("--warn") || "#b26a00",
    ok: style.getPropertyValue("--ok") || "#1a7f4b",
  };
}

// 多条线按顺序取色：默认用强调色、警告色、成功色，避免两条耗时线同色分不清
const SERIES_COLORS = ["accent", "warn", "ok"];

function seriesColor(palette, order) {
  return palette[SERIES_COLORS[order % SERIES_COLORS.length]] || palette.accent;
}

/**
 * 计算绘图区：带右轴时右留白要加宽，左右边距之外的区域才是曲线空间
 */
function plotArea(box, hasRightAxis) {
  const right = hasRightAxis ? RIGHT_AXIS_WIDTH : PADDING.right;
  return {
    left: PADDING.left,
    top: PADDING.top,
    width: box.width - PADDING.left - right,
    height: box.height - PADDING.top - PADDING.bottom,
    rightEdge: box.width - right,
  };
}

/**
 * 画一条数值轴：左轴带横向网格与桶标签，右轴只画刻度和数值
 *
 * 同一个图表里两侧各用各的最大值，请求数与毫秒耗时不必挤在一个量级上。
 */
function axis(ctx, box, palette, labels, maxValue, plot, side = "left") {
  ctx.strokeStyle = palette.line;
  ctx.fillStyle = palette.ink;
  ctx.lineWidth = 1;
  ctx.textAlign = "left";

  const isLeft = side === "left";

  for (let step = 0; step <= 4; step += 1) {
    const value = (maxValue * step) / 4;
    const y = plot.top + plot.height - (plot.height * step) / 4;

    if (isLeft) {
      // 横向网格只画一次，避免左右轴各画一遍把线加深
      ctx.beginPath();
      ctx.moveTo(plot.left, y);
      ctx.lineTo(plot.rightEdge, y);
      ctx.stroke();
      ctx.fillText(shortNumber(value), 6, y + 4);
      continue;
    }

    // 右轴：数值贴在右侧边距里，并补一小段刻度线指回绘图区
    ctx.beginPath();
    ctx.moveTo(plot.rightEdge, y);
    ctx.lineTo(plot.rightEdge + 4, y);
    ctx.stroke();
    ctx.fillText(shortNumber(value), plot.rightEdge + 7, y + 4);
  }

  if (!isLeft) return;

  // 稀疏的桶标签，避免挤成一团
  const stride = Math.max(1, Math.ceil(labels.length / 8));
  labels.forEach((label, index) => {
    if (index % stride !== 0) return;
    const x = plot.left + (plot.width * (index + 0.5)) / labels.length;
    ctx.fillText(label, x - 18, box.height - 6);
  });
}

function shortNumber(value) {
  const num = Number(value);
  if (!Number.isFinite(num)) return "-";
  if (num >= 1000000) return `${(num / 1000000).toFixed(1)}M`;
  if (num >= 1000) return `${(num / 1000).toFixed(1)}k`;
  return String(Math.round(num));
}

/**
 * 柱状图：每个桶一根柱子
 *
 * series: [{label, points:[{bucket, value}]}]
 */
export function barChart(canvas, labels, values) {
  const box = setup(canvas);
  const palette = colors(canvas);
  const plot = plotArea(box, false);
  const maxValue = Math.max(1, ...values.map((value) => Number(value) || 0));

  axis(box.ctx, box, palette, labels, maxValue, plot);

  const slot = plot.width / Math.max(1, values.length);
  const barWidth = Math.max(2, slot * 0.6);
  box.ctx.fillStyle = palette.accent;

  values.forEach((value, index) => {
    const num = Number(value) || 0;
    const height = (plot.height * num) / maxValue;
    const x = plot.left + slot * index + (slot - barWidth) / 2;
    box.ctx.fillRect(x, plot.top + plot.height - height, barWidth, height);
  });
}

/**
 * 折线图：可以叠加多条线（例如请求数与 P95 耗时）
 *
 * series: [{label, values:[...], color?, axis?}]
 * axis 为 "right" 的线走右轴，其余走左轴；两边各自按自己的最大值缩放，
 * 这样「请求数」不会因为和毫秒耗时同轴而被压成一条直线。
 */
export function lineChart(canvas, labels, series) {
  const box = setup(canvas);
  const palette = colors(canvas);
  const hasRightAxis = series.some((item) => item.axis === "right");
  const plot = plotArea(box, hasRightAxis);

  const maxOf = (list) => Math.max(
    1,
    ...list.flatMap((item) => item.values.map((value) => Number(value) || 0)),
  );
  const leftMax = maxOf(series.filter((item) => item.axis !== "right"));
  const rightMax = maxOf(series.filter((item) => item.axis === "right"));

  axis(box.ctx, box, palette, labels, leftMax, plot, "left");
  if (hasRightAxis) axis(box.ctx, box, palette, labels, rightMax, plot, "right");

  series.forEach((item, order) => {
    const maxValue = item.axis === "right" ? rightMax : leftMax;
    const stroke = item.color || seriesColor(palette, order);
    box.ctx.strokeStyle = stroke;
    box.ctx.fillStyle = stroke;
    box.ctx.lineWidth = 2;

    // 缺失的桶直接断开：先把已有的一段画完，下一个有效点重新起笔，不连成假趋势
    let started = false;
    let points = 0;
    item.values.forEach((value, index) => {
      const num = Number(value);
      if (!Number.isFinite(num)) {
        if (started) box.ctx.stroke();
        started = false;
        return;
      }
      const x = plot.left + (plot.width * (index + 0.5)) / item.values.length;
      const y = plot.top + plot.height - (plot.height * num) / maxValue;
      if (!started) {
        box.ctx.beginPath();
        box.ctx.moveTo(x, y);
        started = true;
        points = 1;
        return;
      }
      box.ctx.lineTo(x, y);
      points += 1;
    });
    if (!started) return;
    box.ctx.stroke();
    // 只有一个点的段画不出线，补一个小圆点，否则图上什么都看不见
    if (points === 1) box.ctx.fill();
  });

  legend(box.ctx, box, palette, series);
}

function legend(ctx, box, palette, series) {
  const dualAxis = series.some((item) => item.axis === "right")
    && series.some((item) => item.axis !== "right");
  let x = PADDING.left;
  series.forEach((item, order) => {
    // 双轴时把右轴系列标出来，避免读数时看错刻度
    const label = dualAxis && item.axis === "right" ? `${item.label}（右轴）` : item.label;
    ctx.fillStyle = item.color || seriesColor(palette, order);
    ctx.fillRect(x, 4, 8, 8);
    ctx.fillStyle = palette.ink;
    ctx.fillText(label, x + 12, 12);
    x += 12 + ctx.measureText(label).width + 18;
  });
}
