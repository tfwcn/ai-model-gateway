import { ref } from 'vue'
import { Api, ApiError } from '../legacy/js/api.js'
import { Toast } from '../legacy/js/toast.js'

// Nuxt SPA 内共享同一个 Api / Toast；页面切换不丢密钥与消息。
// 启动横幅里的临时密钥片段名：/admin/ui/#gw_key=...
const BOOTSTRAP_HASH_KEY = 'gw_key'

// 在组件挂载前读取一次：页面初始化就能带上密钥，避免先发一次没有密钥的请求
let startupBootstrapKey: string | null = null
try {
  startupBootstrapKey = consumeBootstrapKeyFromHash()
} catch (error) {
  console.warn('读取启动临时密钥失败', error)
}

const api = new Api()
let startupKeyUsed = false
if (startupBootstrapKey) {
  try {
    api.setKey(startupBootstrapKey)
    startupKeyUsed = true
  } catch (error) {
    // 手工改坏 #gw_key 片段时不能让整个管理台加载失败
    console.warn('启动临时密钥不合法，已忽略', error)
  }
}

const keyVersion = ref(0)
// 连接状态：只表示「当前标签页有没有可用的管理密钥」，不探测网络
const connected = ref(api.hasKey())
let toast: Toast | null = null
let leaveGuard: (() => string) | null = null

export { api, connected, keyVersion }

/**
 * 取走「启动时自动填入临时密钥」的一次性提示标记
 *
 * 密钥在模块加载时就已经写入 Api；布局组件只负责在挂载后提示用户。
 */
export function takeStartupKeyNotice(): boolean {
  const used = startupKeyUsed
  startupKeyUsed = false
  return used
}

export function bindToast(noticeMenu: HTMLElement, toastDock: HTMLElement) {
  toast = new Toast(noticeMenu, toastDock)
}

export function notify(message: string, tone = 'info') {
  if (toast) toast.show(message, tone)
  else console.warn(message)
}

export function setAdminKey(value: string) {
  api.setKey(value)
  connected.value = api.hasKey()
  keyVersion.value += 1
}

/**
 * 连接失效时断开：保留当前页面，只把右上角状态图标变红。
 *
 * 不递增 keyVersion：页面不需要因为「密钥被清掉」而重新挂载、再发一轮必然 401 的请求。
 */
export function disconnectAdmin(): boolean {
  const wasConnected = connected.value || api.hasKey()
  api.setKey('')
  connected.value = false
  return wasConnected
}

/**
 * 读取启动横幅里的临时管理密钥
 *
 * 链接形如 /admin/ui/#gw_key=gw_tmp_xxx。片段不会发给服务端，
 * 读取成功后立即从地址栏移除，只保留在当前标签页的 sessionStorage。
 */
export function consumeBootstrapKeyFromHash(): string | null {
  if (typeof window === 'undefined') return null
  const raw = window.location.hash.replace(/^#/, '')
  if (!raw) return null

  const params = new URLSearchParams(raw)
  const key = params.get(BOOTSTRAP_HASH_KEY)
  if (!key) return null

  params.delete(BOOTSTRAP_HASH_KEY)
  const rest = params.toString()
  const cleaned = `${window.location.pathname}${window.location.search}${rest ? `#${rest}` : ''}`
  window.history.replaceState(null, '', cleaned)
  return key
}

export function setGlobalLeaveGuard(fn: (() => string) | null) {
  leaveGuard = fn
}

export function getGlobalLeaveGuard() {
  return leaveGuard
}

export function guard(error: any) {
  if (error instanceof ApiError) {
    if (error.status === 401 || error.status === 403) {
      const wasConnected = disconnectAdmin()
      if (wasConnected) {
        notify(
          error.status === 401
            ? '连接已断开：密钥失效，点击右上角状态图标重新输入'
            : (error.code === 'forbidden'
              ? '连接已断开：当前密钥没有管理权限，点击右上角状态图标更换'
              : '连接已断开：网关未开放管理接口'),
          'bad',
        )
      }
      return
    }
    if (error.issues && error.issues.length) {
      notify(`${error.message}（共 ${error.issues.length} 处问题）`, 'bad')
      return
    }
    notify(error.message, 'bad')
    return
  }
  notify(`出错：${error?.message || error}`, 'bad')
}
