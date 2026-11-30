/**
 * 图表：统一使用 ECharts（通过 Nuxt 插件注入 window.__echarts）
 *
 * 视图只负责把接口数据整理成 labels + values/series，
 * 这里负责坐标轴、双轴、图例与深浅色主题。
 */

const SERIES_COLORS = ["#2f6feb", "#b26a00", "#1a7f4b", "#8250df", "#cf222e"];

function palette(element) {
  const style = getComputedStyle(element);
  return {
    line: style.getPropertyValue("--line") || "#d8dce3",
    ink: style.getPropertyValue("--muted") || "#6b7280",
    accent: style.getPropertyValue("--accent") || "#2f6feb",
    warn: style.getPropertyValue("--warn") || "#b26a00",
    ok: style.getPropertyValue("--ok") || "#1a7f4b",
  };
}

function mount(element) {
  const echarts = window.__echarts;
  if (!echarts) {
    console.warn("ECharts 插件尚未加载");
    return null;
  }
  let instance = echarts.getInstanceByDom(element);
  if (!instance) {
    instance = echarts.init(element);
    // 容器尺寸变化（切页签、窗口缩放）时自动重排
    if (typeof ResizeObserver !== "undefined") {
      const observer = new ResizeObserver(() => instance.resize());
      observer.observe(element);
      element.__chartObserver = observer;
    }
  }
  return { echarts, instance };
}

function baseOption(element, labels) {
  const colors = palette(element);
  return {
    color: SERIES_COLORS,
    animationDuration: 180,
    grid: { left: 52, right: 18, top: 36, bottom: 28, containLabel: false },
    tooltip: {
      trigger: "axis",
      backgroundColor: "#14161ae8",
      borderWidth: 0,
      textStyle: { color: "#fff", fontSize: 12 },
    },
    legend: {
      top: 4,
      left: 8,
      itemWidth: 10,
      itemHeight: 8,
      textStyle: { color: colors.ink, fontSize: 11 },
    },
    xAxis: {
      type: "category",
      data: labels,
      axisLine: { lineStyle: { color: colors.line } },
      axisTick: { show: false },
      axisLabel: { color: colors.ink, fontSize: 11, hideOverlap: true },
    },
    yAxis: {
      type: "value",
      axisLine: { show: false },
      axisTick: { show: false },
      axisLabel: { color: colors.ink, fontSize: 11 },
      splitLine: { lineStyle: { color: colors.line, type: "dashed" } },
    },
  };
}

/** 柱状图：labels 与 values 一一对应 */
export function barChart(element, labels, values) {
  const mounted = mount(element);
  if (!mounted) return;
  const colors = palette(element);
  const option = {
    ...baseOption(element, labels),
    legend: { show: false },
    series: [{
      type: "bar",
      data: values.map((value) => Number(value) || 0),
      barMaxWidth: 28,
      itemStyle: { color: colors.accent, borderRadius: [4, 4, 0, 0] },
    }],
  };
  mounted.instance.setOption(option, true);
}

/**
 * 折线图：可以叠加多条线（例如请求数与 P95 耗时）
 *
 * series: [{label, values:[...], color?, axis?}]
 * axis 为 "right" 的线走右轴，其余走左轴；两边各自缩放。
 */
export function lineChart(element, labels, series) {
  const mounted = mount(element);
  if (!mounted) return;
  const colors = palette(element);
  const hasRightAxis = series.some((item) => item.axis === "right");
  const option = baseOption(element, labels);

  option.yAxis = hasRightAxis
    ? [
        option.yAxis,
        {
          type: "value",
          axisLine: { show: false },
          axisTick: { show: false },
          axisLabel: { color: colors.ink, fontSize: 11 },
          splitLine: { show: false },
        },
      ]
    : option.yAxis;

  option.series = series.map((item, index) => ({
    name: item.label,
    type: "line",
    data: item.values.map((value) => (Number.isFinite(Number(value)) ? Number(value) : null)),
    yAxisIndex: item.axis === "right" && hasRightAxis ? 1 : 0,
    connectNulls: false,
    showSymbol: true,
    symbolSize: 5,
    lineStyle: { width: 2, color: item.color || SERIES_COLORS[index % SERIES_COLORS.length] },
    itemStyle: { color: item.color || SERIES_COLORS[index % SERIES_COLORS.length] },
    emphasis: { focus: "series" },
  }));

  mounted.instance.setOption(option, true);
}