export const statusLabel = {
  processing: 'Processing', pending_host: 'Awaiting host', approved: 'Approved',
  declined: 'Declined', cancelled: 'Cancelled', rejected: 'Rejected', expired: 'Expired',
}

const DAY = 86_400_000
const pad = (value) => String(value).padStart(2, '0')

export function dateKey(date) {
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`
}

export function parseDate(value) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value || '')) return null
  const [year, month, day] = value.split('-').map(Number)
  const result = new Date(year, month - 1, day, 12)
  return dateKey(result) === value ? result : null
}

export function todayKey() {
  const now = new Date()
  const local = dateKey(now)
  const serverDay = `${now.getUTCFullYear()}-${pad(now.getUTCMonth() + 1)}-${pad(now.getUTCDate())}`
  return local > serverDay ? local : serverDay
}

export function addDays(key, days) {
  const date = parseDate(key)
  date.setDate(date.getDate() + days)
  return dateKey(date)
}

export function nightsBetween(start, end) {
  if (!parseDate(start) || !parseDate(end)) return 0
  const ordinal = (value) => {
    const [year, month, day] = value.split('-').map(Number)
    return Date.UTC(year, month - 1, day) / DAY
  }
  return ordinal(end) - ordinal(start)
}

export function dateLabel(value, withYear = false) {
  const date = parseDate(value)
  return date ? date.toLocaleDateString('en-US', {
    month: 'short', day: 'numeric', ...(withYear ? { year: 'numeric' } : {}),
  }) : 'Select date'
}

export function isBlocked(day, ranges) {
  return ranges.some(({ start_date, end_date }) => start_date <= day && day < end_date)
}

export function validateStay({ checkIn, checkOut, guests, capacity, blocked = [], today = todayKey() }) {
  if (!parseDate(checkIn) || !parseDate(checkOut)) return 'Select check-in and checkout dates.'
  if (checkIn < today) return 'Check-in must be today or later.'
  const nights = nightsBetween(checkIn, checkOut)
  if (nights < 1) return 'Checkout must be after check-in.'
  if (nights > 30) return 'Choose a stay of 30 nights or fewer.'
  if (blocked.some(({ start_date, end_date }) => checkIn < end_date && checkOut > start_date)) {
    return 'One or more nights are unavailable.'
  }
  if (!Number.isInteger(guests) || guests < 1 || guests > capacity) return `Choose 1–${capacity} guests.`
  return ''
}

export function cents(amount) {
  if (typeof amount !== 'string' || !/^\d+(\.\d{1,2})?$/.test(amount)) throw new Error('Invalid price')
  const [dollars, change = ''] = amount.split('.')
  return BigInt(dollars) * 100n + BigInt(change.padEnd(2, '0'))
}

export function displayMoney(amount) {
  if (amount == null) return 'Price pending'
  const value = typeof amount === 'bigint' ? amount : cents(amount)
  return `$${new Intl.NumberFormat('en-US').format(value / 100n)}.${String(value % 100n).padStart(2, '0')}`
}

export function estimate(nightly, cleaning, nights) {
  if (!Number.isInteger(nights) || nights < 1 || nights > 30) return null
  const subtotal = cents(nightly) * BigInt(nights)
  const cleaningFee = cents(cleaning)
  const serviceFee = (subtotal + 5n) / 10n
  return { subtotal, cleaningFee, serviceFee, total: subtotal + cleaningFee + serviceFee }
}

export function eligibleToCancel(status, checkIn, today = todayKey()) {
  return ['pending_host', 'approved'].includes(status) && checkIn > today
}

export function sessionRole(token) {
  if (!token) return null
  try {
    const segment = token.split('.')[1].replaceAll('-', '+').replaceAll('_', '/')
    const { role, exp } = JSON.parse(atob(segment))
    return exp * 1000 > Date.now() && ['guest', 'host'].includes(role) ? role : null
  } catch {
    return null
  }
}

export function createActionKey(issueKey) {
  let previous
  return {
    existing(body) {
      return previous?.fingerprint === JSON.stringify(body) ? previous : null
    },
    forBody(body) {
      const fingerprint = JSON.stringify(body)
      if (previous?.fingerprint !== fingerprint) {
        previous = { fingerprint, key: issueKey(), trace: issueKey() }
      }
      return previous
    },
    reset() { previous = undefined },
  }
}
