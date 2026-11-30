import * as echarts from 'echarts'

export default defineNuxtPlugin(() => {
  // 现有 DOM 视图通过 window.__echarts 复用同一个 ECharts 实例，
  // 后续新增 Vue 页面也可以直接使用 vue-echarts 组件。
  ;(window as any).__echarts = echarts
})
