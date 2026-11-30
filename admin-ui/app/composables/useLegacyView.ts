import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { onBeforeRouteLeave, useRoute, useRouter } from 'vue-router'
import { api, guard, keyVersion, notify, setGlobalLeaveGuard } from './useAdmin'

/**
 * 把现有 DOM 视图挂到 Nuxt 页面。
 *
 * 后续逐页迁移为 Vue 组件时，只需要替换 render 函数，路由/layout 不用动。
 */
export function useLegacyView(render: (root: HTMLElement, ctx: any) => any) {
  const container = ref<HTMLElement | null>(null)
  const route = useRoute()
  const router = useRouter()

  let teardowns: Array<() => void> = []
  let tabSelector: ((key: string) => void) | null = null
  let leaveGuard: (() => string) | null = null

  const ctx = {
    api,
    notice: notify,
    guard,
    initialTab: String(route.query.tab || ''),
    reload: () => mount(),
    setTab: (key: string) => {
      router.replace({
        path: route.path,
        query: { ...route.query, tab: key || undefined },
      })
    },
    registerTabs: (fn: (key: string) => void) => {
      tabSelector = fn
    },
    setLeaveGuard: (fn: () => string) => {
      leaveGuard = fn
      setGlobalLeaveGuard(fn)
    },
    onTeardown: (fn: () => void) => teardowns.push(fn),
  }

  function cleanup() {
    teardowns.forEach((fn) => {
      try { fn() } catch { /* 清理失败不阻塞切换 */ }
    })
    teardowns = []
    tabSelector = null
    leaveGuard = null
    setGlobalLeaveGuard(null)
  }

  async function mount() {
    cleanup()
    const root = container.value
    if (!root) return
    root.replaceChildren()
    try {
      await render(root, ctx)
    } catch (error) {
      guard(error)
    }
  }

  onMounted(mount)
  onBeforeUnmount(cleanup)
  watch(keyVersion, mount)
  watch(
    () => route.query.tab,
    (tab) => { if (tabSelector) tabSelector(String(tab || '')) },
  )
  onBeforeRouteLeave(() => {
    const reason = leaveGuard ? leaveGuard() : ''
    if (!reason) return true
    return window.confirm(`${reason}，离开后这些改动会丢失。确定离开？`)
  })

  return { container }
}
