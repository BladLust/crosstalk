import type { Register, SessionRateLimit } from 'claude-code'

// The plan windows Crosstalk's quota bar knows, by the engine's rate-limit kind.
const WINDOWS: Readonly<Record<string, string>> = { five_hour: '5h', seven_day: 'weekly' }
const DEFAULT_URL = 'http://127.0.0.1:42917'

export const toBuckets = (limits: readonly SessionRateLimit[]) =>
  limits
    .filter(l => WINDOWS[l.kind] !== undefined && Number.isFinite(l.percentUsed))
    .map(l => ({
      window: WINDOWS[l.kind],
      used_pct: l.percentUsed,
      ...(l.resetsAt ? { reset_time: l.resetsAt } : {}),
    }))

/**
 * After each turn, and whenever a plan window moves a whole point, the engine measures the session.
 * Each measurement goes to Crosstalk: the account's plan windows to /api/quota/claude, and the
 * session's effective context window (not the model's nominal one) to CHATROOM_CLAUDE_CONTEXT_LIMIT, which chatroom_hook.py (a process this
 * session starts later) sends with its status updates. No model call, and a server that is down is
 * skipped quietly: the next measurement tries again.
 */
export const register: Register = on => {
  let lastBody = ''
  let lastWindow = 0

  on('session.measure', async ($, e, next) => {
    // Two independent reports: a failure of one never holds back the other.
    try {
      const window = e.context?.window ?? 0
      if (window > 0 && window !== lastWindow) {
        // `window` is the model's nominal size (1M for Opus); the session may run, and compact, in a
        // smaller one. The breakdown's rawMaxTokens is the window actually measured against, and
        // the `summary` breakdown is a local estimate with no request. Asked once per model window.
        let limit = window
        try {
          const raw = (await $.session.usage({ breakdown: 'summary' })).context.breakdown?.rawMaxTokens ?? 0
          if (raw > 0 && raw <= window) limit = raw
        } catch {
          // no breakdown here: the model's window is the best figure there is
        }
        const set = await $.env.set('CHATROOM_CLAUDE_CONTEXT_LIMIT', String(limit))
        if (!set.deny) lastWindow = window
      }
    } catch {
      // the host would not set it: the hook simply reports no limit, as before
    }
    try {
      const buckets = toBuckets(e.rateLimits ?? [])
      const body = JSON.stringify({ source: 'claude_mod', buckets })
      if (buckets.length > 0 && body !== lastBody) {
        const base = ((await $.env.get('CHATROOM_URL')) || DEFAULT_URL).replace(/\/+$/, '')
        const res = await $.http.fetch(`${base}/api/quota/claude`, {
          method: 'POST',
          headers: { 'content-type': 'application/json' },
          body,
          timeoutMs: 2000,
        })
        if (res.ok) lastBody = body
      }
    } catch {
      // Crosstalk not running, or the host refused the request: the next measurement tries again
    }
    return next(e)
  })
}
