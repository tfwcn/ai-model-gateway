<script setup lang="ts">
import { computed, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { normalizeKey } from '../legacy/js/api.js'
import {
  connected,
  disconnectAdmin,
  notify,
  setAdminKey,
} from '../composables/useAdmin'

definePageMeta({ layout: false })

const route = useRoute()
const router = useRouter()
const keyInput = ref('')
const error = ref('')
const busy = ref(false)

// 只接受站内路径，避免 ?redirect=//evil 把登录成功后的跳转带到别处
const target = computed(() => {
  const value = route.query.redirect
  if (typeof value !== 'string') return '/agent'
  if (!value.startsWith('/') || value.startsWith('//') || value === '/login') return '/agent'
  return value
})

async function verifyKey(key: string) {
  // 先用候选密钥探测一次：错误密钥不会覆盖当前仍然有效的密钥
  const response = await fetch('/admin/bootstrap/status', {
    headers: { Authorization: `Bearer ${key}` },
    cache: 'no-store',
  })
  if (response.status === 401) {
    throw new Error('密钥不正确，或临时密钥已随服务重启失效')
  }
  if (response.status === 403) {
    throw new Error('这个密钥没有管理权限，请使用 GATEWAY_API_KEY 或新的临时密钥')
  }
  // 404 表示路由被关闭，但鉴权中间件已经放行，密钥本身是可用的
  if (!response.ok && response.status !== 404) {
    throw new Error(`连接失败（HTTP ${response.status}）`)
  }
}

async function submit() {
  error.value = ''
  if (!keyInput.value.trim()) {
    error.value = '请输入管理密钥'
    return
  }
  busy.value = true
  try {
    const key = normalizeKey(keyInput.value)
    await verifyKey(key)
    setAdminKey(key)
    keyInput.value = ''
    notify('管理接口已连接', 'ok')
    await router.replace(target.value)
  } catch (exc: any) {
    error.value = exc?.message || String(exc)
  } finally {
    busy.value = false
  }
}

function disconnect() {
  disconnectAdmin()
  keyInput.value = ''
  error.value = ''
  notify('已断开连接，可输入新的管理密钥', 'warn')
}
</script>

<template>
  <div class="login-page">
    <section class="login-card">
      <div class="login-brand">
        <span class="logo">GW</span>
        <div>
          <strong>AI Model Gateway</strong>
          <div class="login-sub">管理台</div>
        </div>
      </div>

      <h1>{{ connected ? '更换管理密钥' : '连接管理台' }}</h1>
      <p class="login-note">
        输入 <code>GATEWAY_API_KEY</code>，或启动日志里的临时密钥。
        密钥只保存在当前标签页，关闭标签后失效。
      </p>

      <p v-if="connected" class="login-current">
        当前已连接。重新输入会替换现有密钥。
      </p>

      <form class="login-form" @submit.prevent="submit">
        <label for="login-key">管理密钥</label>
        <UInput
          id="login-key"
          v-model="keyInput"
          type="password"
          autocomplete="off"
          autofocus
          placeholder="GATEWAY_API_KEY 或临时密钥"
        />
        <UButton type="submit" color="primary" :loading="busy" label="连接" class="login-submit" />
      </form>

      <p v-if="error" class="login-error">{{ error }}</p>

      <div class="login-foot">
        <span class="login-tip">连接成功后回到刚才的页面</span>
        <UButton
          v-if="connected"
          color="neutral"
          variant="ghost"
          size="sm"
          label="断开连接"
          @click="disconnect"
        />
      </div>
    </section>
  </div>
</template>

<style scoped>
.login-page {
  min-height: 100vh;
  display: grid;
  place-items: center;
  padding: 24px;
  background:
    radial-gradient(900px 460px at 12% -10%, color-mix(in srgb, var(--accent) 12%, transparent), transparent 62%),
    var(--bg);
}
.login-card {
  width: min(440px, 100%);
  padding: 28px;
  border: 1px solid color-mix(in srgb, var(--line) 85%, transparent);
  border-radius: 20px;
  background: var(--panel);
  box-shadow: 0 24px 60px rgba(15, 23, 42, .12);
}
.login-brand {
  display: flex;
  align-items: center;
  gap: 12px;
}
.login-brand .logo {
  display: inline-grid;
  place-items: center;
  width: 44px;
  height: 44px;
  border-radius: 12px;
  background: linear-gradient(135deg, var(--accent), #7aa2f7);
  color: #fff;
  font-weight: 700;
  letter-spacing: 1px;
}
.login-sub {
  color: var(--muted);
  font-size: 12px;
  margin-top: 2px;
}
.login-card h1 {
  margin: 22px 0 8px;
  font-size: 22px;
}
.login-note {
  margin: 0 0 14px;
  color: var(--muted);
  line-height: 1.55;
}
.login-note code {
  padding: 1px 5px;
  border-radius: 5px;
  background: var(--chip);
}
.login-current {
  margin: 0 0 12px;
  padding: 8px 10px;
  border-radius: 10px;
  background: color-mix(in srgb, var(--ok) 10%, var(--panel));
  color: var(--ok);
  font-size: 13px;
}
.login-form {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.login-form label {
  font-size: 13px;
  color: var(--muted);
}
.login-submit {
  width: 100%;
  justify-content: center;
  margin-top: 4px;
  background: var(--accent);
  border-color: var(--accent);
  color: #fff;
}
.login-submit:hover { filter: brightness(1.06); }
.login-error {
  margin: 12px 0 0;
  color: var(--bad);
  font-size: 13px;
  line-height: 1.5;
}
.login-foot {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  margin-top: 16px;
}
.login-tip {
  color: var(--muted);
  font-size: 12px;
}
</style>