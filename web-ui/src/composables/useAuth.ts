import { ref, computed } from 'vue'
import { wsService } from '@/services/websocket'

// localStorage 仅作为 UI 提示；真正的授权来自服务端 HttpOnly 会话 cookie。
const username = ref<string | null>(localStorage.getItem('auth_username'))
const role = ref<'admin' | 'user' | null>(null)
const isLoggedIn = ref(localStorage.getItem('auth_logged_in') === 'true')
let sessionProbe: Promise<boolean> | null = null

function setAuthenticated(user: string, userRole: 'admin' | 'user' | undefined) {
  role.value = userRole === 'admin' ? 'admin' : 'user'
  username.value = user
  isLoggedIn.value = true

  localStorage.setItem('auth_username', user)
  localStorage.setItem('auth_logged_in', 'true')

  wsService.start()
}

function clearAuthState(redirect = true) {
  username.value = null
  role.value = null
  isLoggedIn.value = false
  sessionProbe = null
  localStorage.removeItem('auth_username')
  localStorage.removeItem('auth_logged_in')

  wsService.stop()

  if (!redirect) return
  if (window.location.pathname !== '/login') {
    window.location.assign('/login')
  }
}

export function useAuth() {
  const isAuthenticated = computed(() => isLoggedIn.value)

  /**
   * 向服务端确认会话是否真实有效。登录标记只决定是否值得探测。
   * 结果在本次页面生命周期内缓存，直到登录/退出/401。
   */
  function ensureSessionChecked(force = false): Promise<boolean> {
    if (sessionProbe && !force) return sessionProbe
    sessionProbe = (async () => {
      try {
        const response = await fetch('/auth/session', {
          headers: { Accept: 'application/json' },
          credentials: 'same-origin',
        })
        if (!response.ok) {
          clearAuthState(false)
          return false
        }
        const data = (await response.json()) as { username?: string; role?: 'admin' | 'user' }
        setAuthenticated(data.username || '', data.role)
        return true
      } catch {
        clearAuthState(false)
        return false
      }
    })()
    return sessionProbe
  }

  async function login(user: string, pass: string): Promise<boolean> {
    try {
      const response = await fetch('/auth/status', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Accept: 'application/json',
        },
        credentials: 'same-origin',
        body: JSON.stringify({ username: user, password: pass }),
      })

      if (!response.ok) return false

      const data = (await response.json()) as { username?: string; role?: 'admin' | 'user' }
      setAuthenticated(data.username || user, data.role)
      sessionProbe = Promise.resolve(true)
      return true
    } catch (e) {
      console.error('Login error', e)
      return false
    }
  }

  async function logout() {
    try {
      await fetch('/auth/logout', {
        method: 'POST',
        credentials: 'same-origin',
      })
    } catch {
      /* 网络失败也要清空本地提示并回到登录页 */
    }
    clearAuthState(true)
  }

  return {
    username,
    isAdmin: computed(() => role.value === "admin"),
    isAuthenticated,
    login,
    logout,
    ensureSessionChecked,
    clearAuthState,
  }
}