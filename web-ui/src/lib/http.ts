import { useAuth } from '@/composables/useAuth'

interface FetchOptions extends RequestInit {
  params?: Record<string, string | number | boolean | undefined>;
}

export class HttpError extends Error {
  status: number
  code?: string

  constructor(message: string, status: number, code?: string) {
    super(message)
    this.name = 'HttpError'
    this.status = status
    this.code = code
  }
}

const WRITE_METHODS = new Set(['POST', 'PUT', 'PATCH', 'DELETE'])

export function readCookie(name: string): string | null {
  const prefix = `${name}=`
  const parts = document.cookie ? document.cookie.split(';') : []
  for (const part of parts) {
    const trimmed = part.trim()
    if (trimmed.startsWith(prefix)) {
      return decodeURIComponent(trimmed.slice(prefix.length))
    }
  }
  return null
}

export function getCsrfToken(): string {
  return readCookie('xy_csrf') || ''
}

export async function http<T = any>(url: string, options: FetchOptions = {}): Promise<T> {
  const { logout } = useAuth()

  const headers = new Headers(options.headers)
  const method = (options.method || 'GET').toUpperCase()

  // 写操作附加 session 绑定 CSRF；cookie 由服务端登录时下发。
  if (WRITE_METHODS.has(method)) {
    const csrfToken = getCsrfToken()
    if (csrfToken) headers.set('X-CSRF-Token', csrfToken)
  }

  if (!headers.has('Accept')) headers.set('Accept', 'application/json')

  // Handle Query Params
  let fullUrl = url
  if (options.params) {
    const searchParams = new URLSearchParams()
    Object.entries(options.params).forEach(([key, value]) => {
      if (value !== undefined && value !== null) {
        searchParams.append(key, String(value))
      }
    })
    const queryString = searchParams.toString()
    if (queryString) {
      fullUrl += (url.includes('?') ? '&' : '?') + queryString
    }
  }

  const config: RequestInit = {
    ...options,
    headers,
    credentials: 'same-origin',
  }

  const response = await fetch(fullUrl, config)

  if (response.status === 401) {
    // 服务端会话失效：清空 UI 提示并回到登录页。
    await logout()
    throw new HttpError('Unauthorized', 401, 'unauthorized')
  }

  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}))
    const detail = (errorData as { detail?: unknown }).detail
    let message = `HTTP error! status: ${response.status}`
    let code: string | undefined
    if (typeof detail === 'string') {
      message = detail
    } else if (detail && typeof detail === 'object') {
      const record = detail as { code?: string; message?: string }
      message = record.message || message
      code = record.code
    }
    throw new HttpError(message, response.status, code)
  }

  // Handle 204 No Content
  if (response.status === 204) {
    return null as T
  }

  return (await response.json()) as T
}