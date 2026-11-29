import { test, expect } from '@playwright/test'
import { join } from 'node:path'
import { addDays, todayKey } from '../bookingDomain.js'

const today = todayKey()
const start = addDays(today, 2)
const end = addDays(today, 4)
const reservation = '32e661d8-5581-4fcf-a0bd-840954abada7'
const trace = 'c2b3c787-1654-4a1e-9d8f-b45846fac138'
const listing = {
  property_id: 2001, title: 'Coast House', address: { city: 'Big Sur', state: 'California' },
  description: 'A quiet coastal home.', capacity: 2, bedrooms: 1, bathrooms: 1, amenities: ['Wi-Fi'],
  host: { host_id: 501, name: 'Avery' }, status: 'active', nightly_price: '175.00', cleaning_fee: '60.00',
  currency: 'USD', available_for_dates: true,
}
const price = {
  nights: 2, nightly_price: '175.00', cleaning_fee: '60.00', subtotal: '350.00',
  service_fee: '35.00', total: '445.00', currency: 'USD',
}
const item = {
  reservation_id: reservation, property: { property_id: 2001, title: listing.title },
  guest_id: 1001, host_id: 501, guest_name: 'Jordan', check_in: start, check_out: end, guest_count: 1,
  booking_datetime: new Date().toISOString(), total: '445.00',
}
const pageOf = (items, page = 1) => ({ items, page, page_size: 12, total: items.length, total_pages: 1 })

async function session(page, role) {
  const payload = Buffer.from(JSON.stringify({ role, exp: Date.now() / 1000 + 3600 })).toString('base64url')
  await page.addInitScript((value) => sessionStorage.setItem('g1_access_token', value), `test.${payload}.signature`)
}

async function mock(page, handler) {
  await page.route('**/api/v1/{bookings,properties}/**', async (route) => {
    const request = route.request()
    const cors = {
      'access-control-allow-origin': '*', 'access-control-allow-methods': 'POST, OPTIONS',
      'access-control-allow-headers': 'authorization, content-type, x-trace-id, x-request-id, idempotency-key',
    }
    if (request.method() === 'OPTIONS') { await route.fulfill({ status: 204, headers: cors }); return }
    const action = new URL(request.url()).pathname.split('/').at(-1)
    const { data, status = 200, error } = await handler(action, request.postDataJSON(), request.headers())
    await route.fulfill({ status, headers: cors, json: error ? { error } : { data } })
  })
}

async function selectDates(page, from = start, to = end) {
  await page.getByRole('button', { name: /^Check-in/ }).click()
  const startButton = page.locator(`[data-day="${from}"]`)
  if (await startButton.count() === 0) await page.getByRole('button', { name: 'Next month' }).click()
  await startButton.click()
  const endButton = page.locator(`[data-day="${to}"]`)
  if (await endButton.count() === 0) await page.getByRole('button', { name: 'Next month' }).click()
  await endButton.click()
}

for (const width of [1440, 1024, 768, 390]) {
  test(`demo gallery and booking controls at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 960 })
    let writes = 0
    await mock(page, (action) => { if (action === 'request') writes++; return { data: null } })
    await page.goto('/bookings?demo=1')
    await expect(page.getByRole('heading', { name: 'The Stillwater' })).toBeVisible()
    await expect(page.getByText('Demo listing')).toBeVisible()
    await expect.poll(() => page.locator('.bk-gallery img').first().evaluate((image) => image.complete && image.naturalWidth > 0)).toBe(true)
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
    expect(await page.locator('.bk-reserve-card').evaluate((card) => getComputedStyle(card).position)).toBe(width > 700 ? 'sticky' : 'static')
    await page.getByRole('button', { name: /View photos/ }).click()
    await expect(page.getByRole('dialog')).toBeVisible()
    await page.keyboard.press('Escape')
    await expect(page.getByRole('dialog')).toHaveCount(0)
    await page.getByRole('button', { name: /^Check-in/ }).click()
    await page.keyboard.press('ArrowRight')
    await expect(page.locator(`[data-day="${addDays(today, 1)}"]`)).toBeFocused()
    await page.keyboard.press('Escape')
    await selectDates(page)
    await page.getByRole('button', { name: 'Add guest' }).click()
    await expect(page.getByText('2 guests', { exact: true })).toBeVisible()
    await expect(page.getByText('$702.00', { exact: true })).toBeVisible()
    if (process.env.BOOKING_SCREENSHOTS && [1440, 390].includes(width)) {
      await page.evaluate(() => window.scrollTo(0, 0))
      await page.screenshot({ path: join(process.env.BOOKING_SCREENSHOTS, `booking-demo-${width}.png`), fullPage: true })
    }
    await page.getByRole('button', { name: 'Preview reservation' }).click()
    await expect(page.getByText('Estimate preview only.', { exact: false })).toBeVisible()
    expect(writes).toBe(0)
  })
}

test('missing live property reports an error with no silent demo fallback', async ({ page }) => {
  await session(page, 'guest')
  await page.routeWebSocket('**/ws/bookings?**', () => {})
  await mock(page, () => ({ status: 404, error: { code: 'PROPERTY_NOT_FOUND' } }))
  await page.goto('/bookings?property_id=2001')
  await expect(page.getByRole('alert')).toHaveText('This property or reservation is unavailable.')
  await expect(page.getByText('Demo listing')).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Reserve', exact: true })).toHaveCount(0)
})

test('guest reserve retry is idempotent and live states are read from Booking', async ({ page }) => {
  await session(page, 'guest')
  let socket, state = 'processing'
  const writes = []
  await page.routeWebSocket('**/ws/bookings?**', (route) => { socket = route })
  await mock(page, async (action, body, headers) => {
    if (action === 'availability') return { data: { unavailable_ranges: [
      { start_date: addDays(today, 1), end_date: start },
    ] } }
    if (action === 'get' && body.property_id) return { data: listing }
    if (action === 'request') {
      expect(body).toEqual({ property_id: 2001, check_in: start, check_out: end, guest_count: 2, guest_message: null })
      writes.push(headers['idempotency-key'])
      if (writes.length === 1) {
        await new Promise((resolve) => setTimeout(resolve, 350))
        return { status: 503, error: { code: 'BROKER_UNAVAILABLE' } }
      }
      return { status: 202, data: { reservation_id: reservation, status: 'processing', trace_id: trace } }
    }
    return { data: { ...item, status: state, price_breakdown: state === 'processing' ? null : price,
      status_history: [{ status: state, actor_id: 'service:booking-worker', at: new Date().toISOString() }] } }
  })
  await page.goto('/bookings?property_id=2001')
  await expect(page.getByRole('heading', { name: 'Coast House' })).toBeVisible()
  await expect(page.getByText('Unavailable nights are marked', { exact: false })).toBeVisible()
  await page.getByRole('button', { name: /^Check-in/ }).click()
  const disabledDate = page.locator(`[data-day="${addDays(today, 1)}"]`)
  if (await disabledDate.count()) await expect(disabledDate).toHaveAttribute('aria-disabled', 'true')
  await page.keyboard.press('Escape')
  await selectDates(page)
  await page.getByRole('button', { name: 'Add guest' }).click()
  await expect(page.getByRole('button', { name: 'Add guest' })).toBeDisabled()
  await page.getByRole('button', { name: 'Reserve', exact: true }).dblclick()
  await expect(page.getByRole('alert')).toHaveText(/temporarily unavailable/)
  expect(writes).toHaveLength(1)
  await page.getByRole('button', { name: 'Reserve', exact: true }).click()
  await expect(page.getByText('Request received.', { exact: false })).toBeVisible()
  expect(writes).toHaveLength(2)
  expect(writes[0]).toBeTruthy()
  expect(writes[0]).toBe(writes[1])
  for (const [status, text] of [
    ['pending_host', 'Your request is awaiting host approval.'],
    ['approved', 'Your reservation is approved.'],
    ['rejected', 'These dates are no longer available.'],
    ['expired', 'The host did not respond within 24 hours. The dates have been released.'],
  ]) {
    state = status
    socket.send(JSON.stringify({ type: 'reservation_status', reservation_id: reservation, status, trace_id: trace,
      reason: status === 'rejected' ? 'DATES_UNAVAILABLE' : null }))
    await expect(page.getByText(text, { exact: true })).toBeVisible()
  }
  await expect(page.getByText('$445.00', { exact: true })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Status history' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Approve', exact: true })).toHaveCount(0)
})

test('guest filters reload data and a disconnected socket falls back to polling', async ({ page }) => {
  await session(page, 'guest')
  let connections = 0, queries = 0
  const scopes = []
  await page.routeWebSocket('**/ws/bookings?**', (socket) => {
    connections++
    socket.close({ code: 1013 })
  })
  await mock(page, (action, body) => {
    expect(action).toBe('byGuest')
    queries++
    scopes.push(body.scope)
    return { data: pageOf([]) }
  })
  await page.goto('/bookings?view=trips')
  await expect(page.getByText('No upcoming trips yet')).toBeVisible()
  await page.getByRole('button', { name: 'Past', exact: true }).click()
  await expect(page.getByText('No past trips yet')).toBeVisible()
  await page.getByRole('button', { name: 'All trips', exact: true }).click()
  await expect(page.getByText('No trips yet', { exact: true })).toBeVisible()
  expect(scopes).toEqual(expect.arrayContaining(['upcoming', 'past', 'all']))
  await expect.poll(() => connections, { timeout: 5000 }).toBeGreaterThan(1)
  const previous = queries
  await expect.poll(() => queries, { timeout: 9000 }).toBeGreaterThan(previous)
})

for (const [verb, status] of [['approve', 'pending_host'], ['decline', 'pending_host'], ['cancel', 'approved']]) {
  test(`host confirms ${verb} with idempotency and scoped property data`, async ({ page }) => {
    await session(page, 'host')
    await page.routeWebSocket('**/ws/bookings?**', () => {})
    let mutation
    await mock(page, (action, body, headers) => {
      if (action === 'byHost') return { data: pageOf([listing]) }
      if (action === 'byProperty') { expect(body.property_id).toBe(2001); return { data: pageOf([{ ...item, status }]) } }
      mutation = { action, body, key: headers['idempotency-key'] }
      return { data: { status: { approve: 'approved', decline: 'declined', cancel: 'cancelled' }[action] } }
    })
    await page.goto('/bookings?view=host')
    await page.getByLabel('Your properties').selectOption('2001')
    await expect(page.getByRole('heading', { name: 'Jordan' })).toBeVisible()
    const label = verb[0].toUpperCase() + verb.slice(1)
    await page.getByRole('button', { name: label, exact: true }).click()
    const dialog = page.getByRole('dialog')
    await expect(dialog).toBeVisible()
    if (verb === 'decline') await dialog.getByLabel('Decline reason', { exact: false }).fill('Maintenance')
    if (verb === 'cancel') await dialog.getByLabel('Cancellation reason', { exact: false }).fill('Maintenance')
    await dialog.getByRole('button', { name: `Confirm ${verb}` }).click()
    await expect(dialog).toHaveCount(0)
    expect(mutation.action).toBe(verb)
    expect(mutation.key).toBeTruthy()
    expect(mutation.body).toEqual({
      reservation_id: reservation,
      ...(verb === 'decline' ? { reason: 'Maintenance' } : verb === 'cancel' ? { cancellation_reason: 'Maintenance' } : {}),
    })
    await expect(page.getByRole('button', { name: 'My trips', exact: true })).toHaveCount(0)
  })
}
