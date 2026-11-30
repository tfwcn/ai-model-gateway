// 管理台 Nuxt 配置：静态生成后由 FastAPI 挂载到 /admin/ui
export default defineNuxtConfig({
  compatibilityDate: '2025-07-15',
  ssr: false,
  modules: ['@nuxt/ui'],
  devtools: { enabled: false },
  app: {
    baseURL: process.env.NUXT_APP_BASE_URL || '/admin/ui/',
    head: {
      title: 'AI Model Gateway 管理台',
      meta: [
        { name: 'viewport', content: 'width=device-width, initial-scale=1' },
        { name: 'color-scheme', content: 'light dark' },
      ],
      link: [
        {
          rel: 'icon',
          href: 'data:image/svg+xml,%3Csvg xmlns=%27http://www.w3.org/2000/svg%27 viewBox=%270 0 64 64%27%3E%3Crect width=%2764%27 height=%2764%27 rx=%2712%27 fill=%27%232f6feb%27/%3E%3Ctext x=%2732%27 y=%2743%27 font-family=%27system-ui,sans-serif%27 font-size=%2726%27 font-weight=%27700%27 fill=%27%23ffffff%27 text-anchor=%27middle%27%3EGW%3C/text%3E%3C/svg%3E',
        },
      ],
    },
  },
  css: ['~/assets/css/main.css', '~/assets/legacy.css'],
  nitro: {
    // 允许管理台「编译前端」把产物先写到临时目录，成功后再合并到线上目录
    output: {
      dir: process.env.NUXT_OUTPUT_DIR || '.output',
    },
    devProxy: {
      '/admin': { target: 'http://127.0.0.1:8000/admin', changeOrigin: true },
      '/v1': { target: 'http://127.0.0.1:8000/v1', changeOrigin: true },
      '/proxy': { target: 'http://127.0.0.1:8000/proxy', changeOrigin: true },
      '/metrics': { target: 'http://127.0.0.1:8000/metrics', changeOrigin: true },
    },
  },
})
