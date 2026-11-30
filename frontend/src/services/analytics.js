// UI analytics for Eric's slice. Buffers ui.* envelopes and flushes every 10s or 20 events.
import { api } from './api.js'

const buffer = []
let timer = null

function actorId(user) {
  return `${user.role}:${user.id}`
}

export function trackUi(user, eventType, payload = {}) {
  if (!user?.role || user.id == null) return
  buffer.push({
    event_id: crypto.randomUUID(),
    event_type: eventType,
    schema_version: 1,
    trace_id: crypto.randomUUID(),
    timestamp: new Date().toISOString(),
    source_service: 'web-client',
    actor_id: actorId(user),
    entity: { entity_type: 'property', entity_id: 'ui' },
    idempotency_key: `${eventType}:${crypto.randomUUID()}`,
    payload,
  })
  if (buffer.length >= 20) flushUi()
  else if (!timer) timer = setTimeout(flushUi, 10000)
}

export async function flushUi() {
  if (timer) {
    clearTimeout(timer)
    timer = null
  }
  if (!buffer.length) return
  const events = buffer.splice(0, 100)
  try {
    await api.analytics.post('/api/v1/events/ingest', { events })
  } catch (err) {
    const status = err?.response?.status
    if (status !== 401 && status !== 403) buffer.unshift(...events)
  }
}

async function get(path, params) {
  const res = await api.analytics.get(path, { params })
  return res.data
}

export function loadGuestDashboard(days) {
  return get('/api/v1/analytics/guest/dashboard', { days })
}

export function loadHostDashboard(days) {
  return get('/api/v1/analytics/host/dashboard', { days })
}

export function loadTopProperties(days, metric = 'bookings') {
  return get('/api/v1/analytics/properties/top', { days, metric, limit: 10 })
}

export function loadFunnel(days) {
  return get('/api/v1/analytics/funnel', { days })
}

export function loadGeo(days, metric = 'bookings') {
  return get('/api/v1/analytics/geo', { days, metric })
}

export function loadPlatform(minutes = 60) {
  return get('/api/v1/analytics/platform/dashboard', { minutes })
}

export function loadAiDashboard(days) {
  return get('/api/v1/analytics/ai/dashboard', { days })
}

export function loadTrace(traceId) {
  return get(`/api/v1/analytics/traces/${encodeURIComponent(traceId)}`)
}
