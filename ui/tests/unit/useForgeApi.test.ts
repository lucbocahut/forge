import { describe, it, expect, vi, beforeEach } from 'vitest'

// This project auto-imports `useState` and `$fetch` (Nuxt/unimport rewrites the bare
// identifiers in app/** source into real imports from '#app/composables/state' and
// '#build/fetch.mjs' at transform time — see ui/.nuxt/imports.d.ts). A plain
// `vi.stubGlobal('useState', ...)` never runs because the composable no longer reads
// those identifiers off globalThis after the rewrite; the mocks below target the
// modules the rewrite actually resolves to instead. `vi.hoisted` is required so the
// mock factories can close over fresh fakes despite `vi.mock` calls being hoisted
// above normal `const`/`import` statements.
const { store, fetchRaw, cache } = vi.hoisted(() => ({
  store: {} as Record<string, { value: any }>,
  fetchRaw: vi.fn(),
  cache: { value: null as any },
}))

vi.mock('#app/composables/state', () => ({
  useState: (key: string, init: () => any) => { store[key] ??= { value: init() }; return store[key] },
}))
vi.mock('../../app/composables/useResource', async () => {
  const { Resources } = await import('../../app/utils/resources')
  return { useResources: () => cache.value ??= new Resources() }
})
vi.mock('#build/fetch.mjs', () => ({
  $fetch: Object.assign(vi.fn(), { raw: fetchRaw }),
}))

const { useForgeApi, ForgeApiError } = await import('../../app/composables/useForgeApi')

beforeEach(() => {
  for (const key of Object.keys(store)) delete store[key]
  fetchRaw.mockReset(); cache.value = null
})

describe('useForgeApi', () => {
  it('records real response timings only when the page opts in, without payloads or query values', async () => {
    const previous = window.location.href
    try {
      fetchRaw.mockResolvedValue({ status: 200, headers: new Headers({ 'server-timing': 'cache_miss;dur=20, request;dur=22' }),
        _data: { ok: true, controls_token: 'private-token' } })
      window.history.replaceState(null, '', '/')
      const api = useForgeApi()
      await api.get('/api/board')
      expect(store['forge-http-timings']!.value).toEqual([])
      window.history.replaceState(null, '', '/?timings=1')
      await api.get('/api/board?work=private-work')
      expect(store['forge-http-timings']!.value).toHaveLength(1)
      const sample = store['forge-http-timings']!.value[0]
      expect(sample).toEqual({ view: 'board', source: 'browser', status: 200, fetchMs: expect.any(Number),
        serverMs: { cache_miss: 20, request: 22 } })
      expect(JSON.stringify(sample)).not.toContain('private')
      expect(fetchRaw).toHaveBeenCalledTimes(2)
    } finally {
      window.history.replaceState(null, '', previous)
    }
  })

  it('get returns the payload and stores controls_token', async () => {
    fetchRaw.mockResolvedValue({ headers: new Headers(), status: 200, ok: true, _data: { ok: true, controls_token: 'tok-1', value: 42 } })
    const api = useForgeApi()
    const payload = await api.get('/api/status')
    expect(payload).toEqual({ ok: true, controls_token: 'tok-1', value: 42 })
    expect(api.token.value).toBe('tok-1')
  })

  it('get on a 200 {ok:false} response throws ForgeApiError with status and reason', async () => {
    fetchRaw.mockResolvedValue({ headers: new Headers(), status: 200, ok: true, _data: { ok: false, reason: 'nope' } })
    const api = useForgeApi()
    await expect(api.get('/api/status')).rejects.toBeInstanceOf(ForgeApiError)
    await expect(api.get('/api/status')).rejects.toMatchObject({ status: 200, message: 'nope' })
  })

  it('get normalizes a thrown FetchError to ForgeApiError', async () => {
    fetchRaw.mockRejectedValue({ response: { status: 503, _data: { reason: 'down' } } })
    const api = useForgeApi()
    await expect(api.get('/api/status')).rejects.toBeInstanceOf(ForgeApiError)
    await expect(api.get('/api/status')).rejects.toMatchObject({ status: 503, message: 'down' })
  })

  it('redirects once when requests in several components expire together', async () => {
    const replace = vi.spyOn(window.location, 'replace').mockImplementation(() => {})
    try {
      fetchRaw.mockRejectedValue({ response: { status: 401, _data: { reason: 'Sign in again' } } })
      const first = useForgeApi(), second = useForgeApi()
      const results = await Promise.allSettled([
        first.get('/api/board'), second.get('/api/runtime'), second.act('/api/settings/sync', {}),
      ])
      expect(results.every(result => result.status === 'rejected')).toBe(true)
      expect(replace).toHaveBeenCalledExactlyOnceWith('/login')
    } finally { replace.mockRestore() }
  })

  it('act sends X-Forge-Action equal to the stored token and Content-Type json', async () => {
    fetchRaw
      .mockResolvedValueOnce({ headers: new Headers(), status: 200, ok: true, _data: { ok: true, controls_token: 'secret-token' } })
      .mockResolvedValueOnce({ headers: new Headers(), status: 200, ok: true, _data: { ok: true } })
    const api = useForgeApi()
    await api.get('/api/status')
    await api.act('/api/deploy', { thing: 1 })
    const call = fetchRaw.mock.calls[1]
    expect(call[0]).toBe('/api/deploy')
    expect(call[1].headers).toEqual({ 'Content-Type': 'application/json', 'X-Forge-Action': 'secret-token' })
  })

  it('act on a 403 rejection with no reason throws the out-of-date message', async () => {
    fetchRaw.mockRejectedValue({ response: { status: 403, _data: {} } })
    const api = useForgeApi()
    await expect(api.act('/api/deploy', {})).rejects.toMatchObject({ status: 403, message: 'This page is out of date. Refresh and try again.' })
  })

  it('act on a rejection with no response throws the generic message', async () => {
    fetchRaw.mockRejectedValue(new Error('network down'))
    const api = useForgeApi()
    await expect(api.act('/api/deploy', {})).rejects.toMatchObject({ status: 0, message: 'Forge did not accept the action.' })
  })

  it('get defaults to a 15 s abort signal', async () => {
    fetchRaw.mockResolvedValue({ headers: new Headers(), status: 200, ok: true, _data: { ok: true } })
    const spy = vi.spyOn(AbortSignal, 'timeout')
    const api = useForgeApi()
    await api.get('/api/board')
    expect(spy).toHaveBeenCalledWith(15000)
    expect((fetchRaw.mock.calls[0] as any)[1].signal).toBeInstanceOf(AbortSignal)
    spy.mockRestore()
  })

  it('get honours an explicit timeout', async () => {
    fetchRaw.mockResolvedValue({ headers: new Headers(), status: 200, ok: true, _data: { ok: true } })
    const spy = vi.spyOn(AbortSignal, 'timeout')
    const api = useForgeApi()
    await api.get('/api/runtime?state=open', { timeout: 30000 })
    expect(spy).toHaveBeenCalledWith(30000)
    spy.mockRestore()
  })
  it('reuses the exact payload on 304 and drops validators after an action', async () => {
    const payload = { ok: true, controls_token: 'first', value: 42 }
    fetchRaw.mockResolvedValueOnce({ status: 200, headers: new Headers({ etag: '"one"' }), _data: payload })
      .mockResolvedValueOnce({ status: 304, headers: new Headers(), _data: undefined })
      .mockResolvedValueOnce({ status: 200, headers: new Headers(), _data: { ok: true } })
      .mockResolvedValueOnce({ status: 200, headers: new Headers({ etag: '"two"' }), _data: { ...payload, controls_token: 'second' } })
    const api = useForgeApi()
    expect(await api.get('/api/board')).toBe(payload)
    api.token.value = ''
    expect(await api.get('/api/board')).toBe(payload)
    expect(fetchRaw.mock.calls[1][1].headers['If-None-Match']).toBe('"one"')
    expect(api.token.value).toBe('first')
    await api.act('/api/repositories/disable', { repo_id: 1, revision: 'r' })
    await api.get('/api/board')
    expect(fetchRaw.mock.calls[3][1].headers['If-None-Match']).toBeUndefined()
    expect(api.token.value).toBe('second')
  })

})
