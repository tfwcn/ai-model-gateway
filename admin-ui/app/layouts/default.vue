<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  api,
  bindToast,
  connected,
  getGlobalLeaveGuard,
  notify,
  setGlobalLeaveGuard,
  takeStartupKeyNotice,
} from '../composables/useAdmin'

const route = useRoute()
const router = useRouter()
const views = [
  { to: '/agent', label: 'AI 数据源助手' },
  { to: '/usage', label: '用量与性能' },
  { to: '/audit', label: '审计明细' },
  { to: '/users', label: '用户密钥' },
  { to: '/config', label: '模型配置' },
  { to: '/backups', label: '备份与回滚' },
]

const activePath = computed(() => route.path.replace(/^\/admin\/ui/, '') || '/agent')

// 右上角维护菜单：重启服务 / 只编译前端
const menuOpen = ref(false)
const menuRef = ref<HTMLElement | null>(null)
const building = ref(false)

const connectionLabel = computed(() => (
  connected.value
    ? '管理接口已连接，点击更换密钥'
    : '未连接，点击输入管理密钥'
))

function openLogin() {
  // 已经断开时没有可保存的改动：别让离开确认再弹一次
  if (!connected.value) setGlobalLeaveGuard(null)
  router.push({ path: '/login', query: { redirect: route.fullPath } })
}

function leaveGuard(event: BeforeUnloadEvent) {
  const guard = getGlobalLeaveGuard()
  const reason = guard ? guard() : ''
  if (!reason) return
  event.preventDefault()
  event.returnValue = ''
}

async function restartService() {
  menuOpen.value = false
  if (!window.confirm('重启服务会中断正在进行的请求，确定继续？')) return
  const key = api.hasKey() ? api.key : (sessionStorage.getItem('gateway.admin.apiKey') || '')
  try {
    const response = await fetch('/admin/restart', {
      method: 'POST',
      headers: {
        Authorization: `Bearer ${key}`,
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({ confirm: true }),
    })
    const body = await response.json().catch(() => ({}))
    if (!response.ok) {
      throw new Error(body.detail || body.error?.message || `HTTP ${response.status}`)
    }
    alert(body.message || '服务正在重启，请稍候刷新页面')
    const started = Date.now()
    const timer = window.setInterval(async () => {
      try {
        const health = await fetch('/health', { cache: 'no-store' })
        if (health.ok) {
          window.clearInterval(timer)
          window.location.reload()
        }
      } catch {
        // 重启期间连接失败是预期行为
      }
      if (Date.now() - started > 60000) {
        window.clearInterval(timer)
        alert('服务重启超时，请检查日志后手动处理')
      }
    }, 1000)
  } catch (error: any) {
    alert(`重启失败：${error.message || error}`)
  }
}

/** 只重新编译管理台静态产物，不重启后端进程 */
async function buildFrontend() {
  if (building.value) return
  menuOpen.value = false
  if (!window.confirm('重新编译管理台前端？不会重启服务，编译完成后页面会自动刷新。')) return
  const key = api.hasKey() ? api.key : (sessionStorage.getItem('gateway.admin.apiKey') || '')
  building.value = true
  try {
    const response = await fetch('/admin/ui/build', {
      method: 'POST',
      headers: {
        Authorization: `Bearer ${key}`,
        'Content-Type': 'application/json',
      },
      body: '{}',
    })
    const body = await response.json().catch(() => ({}))
    if (!response.ok) {
      throw new Error(body.detail || body.error?.message || `HTTP ${response.status}`)
    }
    const seconds = Math.max(0.1, Number(body.duration_ms || 0) / 1000).toFixed(1)
    notify(`前端编译完成（${body.files} 个文件，${seconds}s），正在刷新…`, 'ok')
    window.setTimeout(() => window.location.reload(), 1200)
  } catch (error: any) {
    alert(`前端编译失败：${error.message || error}`)
  } finally {
    building.value = false
  }
}

/** 点击菜单外部时收起，避免遮挡顶栏 */
function onDocumentClick(event: MouseEvent) {
  if (!menuOpen.value) return
  if (menuRef.value && !menuRef.value.contains(event.target as Node)) menuOpen.value = false
}

onMounted(() => {
  bindToast(
    document.getElementById('notice-menu') as HTMLElement,
    document.getElementById('toast-dock') as HTMLElement,
  )
  window.addEventListener('beforeunload', leaveGuard)
  document.addEventListener('click', onDocumentClick)

  // 临时密钥已在模块加载时写入 Api；这里只补一次提示
  if (takeStartupKeyNotice()) {
    notify('已使用启动时生成的临时密钥连接管理台（服务重启后失效）', 'ok')
  }

  // 兼容旧版 #usage / #config 书签
  const legacy = location.hash.replace(/^#/, '').split('/')[0]
  const target = views.find((item) => item.to === `/${legacy}`)
  if (target) router.replace(target.to)
})

onBeforeUnmount(() => {
  window.removeEventListener('beforeunload', leaveGuard)
  document.removeEventListener('click', onDocumentClick)
})
</script>

<template>
  <header class="topbar">
    <div class="brand">
      <span class="logo">GW</span>
      <span class="title">AI Model Gateway 管理台</span>
    </div>
    <nav id="tabs" class="tabs">
      <UButton
        v-for="item in views"
        :key="item.to"
        class="tab"
        color="neutral"
        variant="ghost"
        :label="item.label"
        :aria-selected="activePath === item.to"
        @click="router.push(item.to)"
      />
    </nav>
    <span class="topbar-spacer" />
    <button
      class="conn-status"
      :class="connected ? 'is-on' : 'is-off'"
      type="button"
      :title="connectionLabel"
      :aria-label="connectionLabel"
      @click="openLogin"
    >
      <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor"
           stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
        <circle cx="7.5" cy="15.5" r="4.5" />
        <path d="m10.7 12.3 8.3-8.3" />
        <path d="m16 7 3 3" />
        <path d="m18 5 2 2" />
      </svg>
      <span class="conn-dot" />
    </button>
    <div id="notice-menu" class="notice-menu" />
    <div ref="menuRef" class="restart-menu">
      <button
        class="icon-button danger"
        type="button"
        :title="building ? '正在编译前端…' : '服务维护'"
        :aria-label="building ? '正在编译前端' : '服务维护'"
        :disabled="building"
        aria-haspopup="menu"
        :aria-expanded="menuOpen"
        @click.stop="menuOpen = !menuOpen"
      >
        <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor"
             stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <path d="M12 2v10" />
          <path d="M18.4 6.6a9 9 0 1 1-12.8 0" />
        </svg>
      </button>
      <div v-if="menuOpen" class="restart-popover" role="menu">
        <button class="restart-item danger" type="button" role="menuitem" @click="restartService">
          <strong>重启服务</strong>
          <small>中断进行中的请求，重新加载后端代码</small>
        </button>
        <button class="restart-item" type="button" role="menuitem" :disabled="building" @click="buildFrontend">
          <strong>{{ building ? '正在编译前端…' : '编译前端' }}</strong>
          <small>只更新管理台静态文件，不重启服务</small>
        </button>
      </div>
    </div>
  </header>

  <main id="main">
    <slot />
  </main>

  <div id="toast-dock" class="toast-dock" />
</template>
