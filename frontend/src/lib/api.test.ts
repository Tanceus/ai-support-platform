import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { api, ApiError, query, setAccessToken, setSignedOutHandler } from './api'

const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status })
const fetchMock = vi.fn<typeof fetch>()

beforeEach(() => vi.stubGlobal('fetch', fetchMock))
afterEach(() => { fetchMock.mockReset(); setAccessToken(null); vi.unstubAllGlobals() })

test('renews an expired token once and repeats the request', async () => {
  setAccessToken('old')
  fetchMock
    .mockResolvedValueOnce(json(401, {}))
    .mockResolvedValueOnce(json(200, { access_token: 'new' }))
    .mockResolvedValueOnce(json(200, { ok: true }))
  await expect(api('/me')).resolves.toEqual({ ok: true })
  const retry = fetchMock.mock.calls[2]![1]!
  expect(new Headers(retry.headers).get('Authorization')).toBe('Bearer new')
})

test('parallel requests share a single refresh', async () => {
  setAccessToken('old')
  let refreshes = 0
  let renewed = false
  // jsdom has no Web Locks, so provide a minimal queue with the same contract.
  let tail: Promise<unknown> = Promise.resolve()
  vi.stubGlobal('navigator', { locks: { request: (_: string, run: () => Promise<unknown>) => (tail = tail.then(run)) } })
  fetchMock.mockImplementation(async (url) => {
    if (String(url).endsWith('/auth/refresh')) { refreshes++; renewed = true; return json(200, { access_token: 'new' }) }
    return renewed ? json(200, {}) : json(401, {})
  })
  await Promise.all([api('/a'), api('/b'), api('/c')])
  expect(refreshes).toBe(1)
})

test('signs out when the session cannot be renewed', async () => {
  const signedOut = vi.fn()
  setSignedOutHandler(signedOut)
  setAccessToken('old')
  fetchMock.mockImplementation(async () => json(401, { title: 'Sign in to continue', code: 'unauthenticated' }))
  await expect(api('/me')).rejects.toBeInstanceOf(ApiError)
  expect(signedOut).toHaveBeenCalledOnce()
})

test('reports a lost connection in plain words', async () => {
  fetchMock.mockRejectedValue(new TypeError('failed'))
  await expect(api('/me')).rejects.toMatchObject({ code: 'offline' })
})

test('leaves empty values out of query strings', () => {
  expect(query({ a: '', b: null, c: 'x y' })).toBe('?c=x+y')
})
