/** API client. The access token lives in memory only; the refresh token is an HttpOnly cookie. */

export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
    readonly detail = '',
    readonly fields: { field: string; message: string }[] = [],
  ) {
    super(message)
  }
}

let accessToken: string | null = null
let onSignedOut: () => void = () => {}

export const setAccessToken = (token: string | null) => { accessToken = token }
export const setSignedOutHandler = (handler: () => void) => { onSignedOut = handler }

type TokenResponse = { access_token: string }

async function toError(response: Response): Promise<ApiError> {
  const body = await response.json().catch(() => null)
  return new ApiError(
    response.status,
    body?.code ?? 'unknown',
    body?.title ?? 'Something went wrong. Please try again.',
    body?.detail,
    body?.errors,
  )
}

/** Tabs share one refresh at a time: a token used twice would look stolen and end the session. */
export async function refreshSession(): Promise<boolean> {
  const before = accessToken
  const run = async () => {
    if (accessToken !== before) return accessToken !== null
    const response = await fetch('/api/v1/auth/refresh', { method: 'POST' })
    if (!response.ok) {
      accessToken = null
      return false
    }
    accessToken = ((await response.json()) as TokenResponse).access_token
    return true
  }
  return navigator.locks ? navigator.locks.request('session-refresh', run) : run()
}

export async function rawRequest(path: string, init: RequestInit = {}): Promise<Response> {
  const send = () => {
    const headers = new Headers(init.headers)
    if (accessToken) headers.set('Authorization', `Bearer ${accessToken}`)
    return fetch(`/api/v1${path}`, { ...init, headers })
  }
  let response: Response
  try {
    response = await send()
    if (response.status === 401 && accessToken) {
      if (await refreshSession()) response = await send()
      else onSignedOut()
    }
  } catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') throw error
    throw new ApiError(0, 'offline', 'Cannot reach the server. Check your connection.')
  }
  if (!response.ok) throw await toError(response)
  return response
}

export async function api<T>(
  path: string,
  options: { method?: string; body?: unknown; key?: string } = {},
): Promise<T> {
  const headers: Record<string, string> = {}
  if (options.key) headers['Idempotency-Key'] = options.key
  let body: BodyInit | undefined
  if (options.body instanceof FormData) body = options.body
  else if (options.body !== undefined) {
    body = JSON.stringify(options.body)
    headers['Content-Type'] = 'application/json'
  }
  const response = await rawRequest(path, { method: options.method ?? 'GET', body, headers })
  return (response.status === 204 ? undefined : await response.json()) as T
}

export const query = (params: Record<string, string | number | null | undefined>) => {
  const search = new URLSearchParams()
  for (const [key, value] of Object.entries(params))
    if (value !== null && value !== undefined && value !== '') search.set(key, String(value))
  const text = search.toString()
  return text ? `?${text}` : ''
}

export type Page<T> = { items: T[]; next_cursor: string | null }
