import { api } from '../composables/useAdmin'

/**
 * 管理台入口守卫
 *
 * 没有密钥时先去登录页，已经登录时允许主动打开登录页更换密钥。
 * 密钥是否仍然有效由接口请求判定；失效时页面只把右上角状态图标变红，
 * 用户点图标再回到这里重新输入。
 */
export default defineNuxtRouteMiddleware((to) => {
  if (to.path === '/login') return
  if (api.hasKey()) return
  return navigateTo({
    path: '/login',
    query: { redirect: to.fullPath },
  })
})