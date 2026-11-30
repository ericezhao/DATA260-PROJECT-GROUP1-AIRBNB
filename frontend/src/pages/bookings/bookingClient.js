import { api, API_URLS, clearToken, getErrorInfo } from '../../services/api.js'
import { cents } from './bookingDomain.js'

async function post(client, path, body, options = {}) {
  const response = await client.post(path, body, {
    ...options,
    validateStatus: (status) => (status >= 200 && status < 300) || status === 401,
  })
  if (response.status === 401) {
    clearToken()
    throw Object.assign(new Error('Authentication required'), { response })
  }
  return response.data
}

export function booking(action, body, options) {
  return post(api.bookings, `/api/v1/bookings/${action}`, body, options)
}

export function property(action, body, options) {
  return post(api.properties, `/api/v1/properties/${action}`, body, options)
}

export async function loadProperty(propertyId, signal, dates = {}) {
  const result = await property('get', { property_id: propertyId, ...dates }, { signal })
  if (result?.property_id !== propertyId || !result.title || !Number.isSafeInteger(result.capacity)
      || result.capacity < 1 || result.currency !== 'USD') throw new Error('Invalid property details')
  cents(result.nightly_price)
  cents(result.cleaning_fee)
  return result
}

export function propertyImages(propertyRecord, allowBundled = false) {
  const candidates = propertyRecord.photos ?? propertyRecord.images
  if (!Array.isArray(candidates)) return []
  const position = (item) => Number.isInteger(item?.position) ? item.position : Number.MAX_SAFE_INTEGER
  return [...candidates].sort((left, right) => position(left) - position(right)).flatMap((entry, index) => {
    const value = typeof entry === 'string' ? entry : entry?.url ?? entry?.photo_url
    if (typeof value !== 'string') return []
    try {
      const resolved = new URL(value, allowBundled ? window.location.origin : API_URLS.properties)
      return ['http:', 'https:'].includes(resolved.protocol)
        ? [{ src: resolved.href, alt: entry?.alt || `${propertyRecord.title || 'Property'} — photo ${index + 1}` }] : []
    } catch { return [] }
  })
}

export function bookingError(error) {
  const { status, code, message } = getErrorInfo(error)
  if (status === 401) return 'Sign in to continue with this reservation.'
  if (status === 403) return 'Your account does not have access to this reservation or property.'
  if (status === 404) return 'This property or reservation is unavailable.'
  if (status === 503) return 'The service is temporarily unavailable. Try again in a moment.'
  if (status === 409 || status === 422) return message
  if (code === 'NETWORK_ERROR') return 'We could not load the service. Check your connection and try again.'
  return 'Something went wrong while loading your reservation.'
}

export function socketAddress(token) {
  const configured = import.meta.env.VITE_BOOKING_WS_URL
  if (!configured && !API_URLS.bookings) throw new Error('Booking address is missing')
  const url = new URL(configured || '/ws/bookings', API_URLS.bookings || window.location.origin)
  if (!configured) url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:'
  if (!['ws:', 'wss:'].includes(url.protocol)) throw new Error('Invalid Booking WebSocket address')
  url.searchParams.set('token', token)
  return url.href
}


export function propertySocketAddress(propertyId, token) {
  if (!API_URLS.properties) throw new Error('Property address is missing')
  const url = new URL(`/ws/properties/${propertyId}/availability`, API_URLS.properties)
  url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:'
  url.searchParams.set('token', token)
  return url.href
}
