# 管理台（Nuxt）

管理台前端使用 Nuxt 4 + Nuxt UI + ECharts。

## 开发

```bash
cd admin-ui
npm install
npm run dev
```

Nuxt 开发服务器会把 `/admin`、`/v1`、`/proxy`、`/metrics` 代理到
`http://127.0.0.1:8000`。打开：

```text
http://127.0.0.1:3000/admin/ui/
```

## 构建

```bash
npm run generate
```

静态产物在 `.output/public`，FastAPI 会优先挂载这个目录到 `/admin/ui`。
未构建时服务会回退到旧的 `web/` 静态目录。

## 依赖

- `@nuxt/ui`：管理台外壳与后续 Vue 页面统一使用 Nuxt UI 组件。
- `echarts` + `vue-echarts`：图表统一使用 ECharts，不再手写 canvas 绘图。
- 页面按 Nuxt 标准拆分：`app/pages/agent.vue`、`usage.vue`、`audit.vue`、
  `users.vue`、`config.vue`、`backups.vue`。
- 公共导航/密钥/重启按钮在 `app/layouts/default.vue`。
- 现有 DOM 视图通过 `app/legacy/` 挂载；后续可以逐页迁移为 Vue 组件，
  不再继续在 legacy 目录里堆功能。