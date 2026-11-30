// property-service API calls (API doc section 7). Responses are unwrapped by api.js,
// so `res.data` is the payload; `res.headers['x-cache']` carries HIT / MISS / BYPASS.
import { api, API_URLS, getToken } from './api.js'

const p = api.properties
const post = (action, body) => p.post(`/api/v1/properties/${action}`, body ?? {})

export const propertyApi = {
  get: (propertyId, checkIn, checkOut) =>
    post('get', { property_id: propertyId, ...(checkIn && checkOut ? { check_in: checkIn, check_out: checkOut } : {}) }),
  search: (filters) => post('search', filters),
  create: (body) => post('create', body),
  update: (body) => post('update', body),
  remove: (propertyId) => post('delete', { property_id: propertyId }),
  byHost: (filters) => post('byHost', filters),
  save: (propertyId) => post('save', { property_id: propertyId }),
  unsave: (propertyId) => post('unsave', { property_id: propertyId }),
  saved: (page = 1, pageSize = 20) => post('saved', { page, page_size: pageSize }),
  availability: (propertyId, startDate, endDate) =>
    post('availability', { property_id: propertyId, start_date: startDate, end_date: endDate }),
  updateAvailability: (propertyId, expectedVersion, changes) =>
    post('availability/update', { property_id: propertyId, expected_version: expectedVersion, changes }),
}

// Image URLs from the API are relative to property-service.
export const mediaUrl = (path) => (path ? `${API_URLS.properties}${path}` : null)
export const poolUrl = (fileKey) => `${API_URLS.properties}/media/pool/${fileKey}`
export const poolKeys = (type) => Array.from({ length: 8 }, (_, i) => `${type}_${String(i + 1).padStart(2, '0')}.jpg`)

// Live availability: WS /ws/properties/{id}/availability?token=<jwt>
export function availabilitySocketUrl(propertyId) {
  const base = API_URLS.properties.replace(/^http/, 'ws')
  return `${base}/ws/properties/${propertyId}/availability?token=${encodeURIComponent(getToken() || '')}`
}

export const PROPERTY_TYPES = ['apartment', 'house', 'condo', 'cabin', 'private_room', 'shared_room']
export const AMENITIES = ['wifi', 'kitchen', 'parking', 'washer', 'air_conditioning', 'heating', 'pool',
  'pet_friendly', 'workspace', 'tv', 'hot_tub', 'ev_charger']
export const SORTS = [
  ['relevance', 'Best match'], ['price_asc', 'Price: low to high'], ['price_desc', 'Price: high to low'],
  ['rating', 'Top rated'],
]
export const label = (v) => String(v).replace(/_/g, ' ')
