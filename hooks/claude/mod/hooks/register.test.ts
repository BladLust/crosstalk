import type { HttpResponse, On, SessionRateLimit, UsageUnit } from 'claude-code'
import { expect, mock, test } from 'claude-code/testing'

const FIVE_HOUR: SessionRateLimit = { kind: 'five_hour', percentUsed: 18, resetsAt: '2026-12-21T17:20:00Z' }
const SEVEN_DAY: SessionRateLimit = { kind: 'seven_day', percentUsed: 48, resetsAt: '2026-12-24T12:00:00Z' }
const LIMITS: SessionRateLimit[] = [FIVE_HOUR, SEVEN_DAY, { kind: 'spend_limit', percentUsed: 3 }]
const OK: HttpResponse = { status: 200, ok: true, headers: {}, text: '{}' }

const measure = (rateLimits: SessionRateLimit[], window = 1000000) => ({
  context: { window, tokens: 1000, percent: 0 },
  rateLimits,
  changed: ['rateLimits', 'context'] as UsageUnit[],
})

// What sits beneath the plugin in a session: the engine echoes a measurement, keeps env writes, and
// measures context against `rawMax` (a compaction window smaller than the model's, as in the app).
const engine = (on: On, env: Record<string, string> = {}, rawMax = 400000) => {
  const written: Record<string, string | undefined> = {}
  mock.env(on, env)
  on('session.measure', (_, e) => ({ changed: e.changed }))
  on('session.usage', () => ({
    value: {
      startedAt: 0,
      context: { window: 1000000, breakdown: { rawMaxTokens: rawMax } },
      rateLimits: [],
    } as never,
  }))
  on('env.set', (_, e) => {
    written[e.name] = e.value
    return { value: {} }
  })
  return written
}

test('a measurement posts the plan windows and sets the context limit for the hook', async ($, on) => {
  const written = engine(on)
  const posts: { url: string; body: unknown }[] = []
  on('http.fetch', (_, e) => {
    posts.push({ url: e.url, body: JSON.parse(String(e.init?.body ?? 'null')) })
    return { value: OK }
  })

  await $.session.measure(measure(LIMITS))

  expect(posts).toEqual([{
    url: 'http://127.0.0.1:42917/api/quota/claude',
    body: {
      source: 'claude_mod',
      buckets: [
        { window: '5h', used_pct: 18, reset_time: '2026-12-21T17:20:00Z' },
        { window: 'weekly', used_pct: 48, reset_time: '2026-12-24T12:00:00Z' },
      ],
    },
  }])
  expect(written).toEqual({ CHATROOM_CLAUDE_CONTEXT_LIMIT: '400000' })

  // the same figures are not sent again; a moved point is
  await $.session.measure(measure(LIMITS))
  expect(posts.length).toBe(1)
  await $.session.measure(measure([{ ...FIVE_HOUR, percentUsed: 19 }, SEVEN_DAY]))
  expect(posts.length).toBe(2)
})

test('a server that is down is skipped and tried again next time', async ($, on) => {
  engine(on, { CHATROOM_URL: 'http://127.0.0.1:5/' })
  const urls: string[] = []
  let isUp = false
  on('http.fetch', (_, e) => {
    urls.push(e.url)
    if (!isUp) throw new Error('connection refused')
    return { value: OK }
  })

  await $.session.measure(measure(LIMITS))
  isUp = true
  await $.session.measure(measure(LIMITS))

  expect(urls).toEqual(['http://127.0.0.1:5/api/quota/claude', 'http://127.0.0.1:5/api/quota/claude'])
})

test('without a breakdown the model window is used', async ($, on) => {
  const written: Record<string, string | undefined> = {}
  mock.env(on, {})
  on('session.measure', (_, e) => ({ changed: e.changed }))
  on('session.usage', () => {
    throw new Error('no breakdown here')
  })
  on('env.set', (_, e) => {
    written[e.name] = e.value
    return { value: {} }
  })
  on('http.fetch', () => ({ value: OK }))

  await $.session.measure(measure(LIMITS, 200000))

  expect(written).toEqual({ CHATROOM_CLAUDE_CONTEXT_LIMIT: '200000' })
})

test('a refused env write still lets the quota through', async ($, on) => {
  mock.env(on, {})
  on('session.measure', (_, e) => ({ changed: e.changed }))
  on('env.set', () => ({ deny: 'launch-only here' }))
  let posts = 0
  on('http.fetch', () => {
    posts += 1
    return { value: OK }
  })

  await $.session.measure(measure(LIMITS))

  expect(posts).toBe(1)
})

test('off a subscription there is nothing to post', async ($, on) => {
  engine(on)
  let calls = 0
  on('http.fetch', () => {
    calls += 1
    return { value: OK }
  })

  await $.session.measure(measure([]))

  expect(calls).toBe(0)
})
