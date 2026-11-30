import { test, expect } from '@playwright/test'
import { join } from 'node:path'
import { addDays, todayKey } from '../bookingDomain.js'
import { mockDemoGallery } from './demo-gallery.fixture.js'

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
  const user = role === 'host'
    ? { id: 501, role, name: 'Avery', email: 'avery@example.test' }
    : { id: 1001, role, name: 'Jordan', email: 'jordan@example.test' }
  const payload = Buffer.from(JSON.stringify({
    sub: String(user.id), role, exp: Math.floor(Date.now() / 1000) + 3600,
  })).toString('base64url')
  const token = `test.${payload}.signature`
  await page.route(/\/api\/v1\/auth\/me$/, async (route) => {
    const request = route.request()
    const headers = {
      'access-control-allow-origin': '*', 'access-control-allow-methods': 'GET, OPTIONS',
      'access-control-allow-headers': 'authorization, x-trace-id, x-request-id',
    }
    if (request.method() === 'OPTIONS') {
      await route.fulfill({ status: 204, headers })
      return
    }
    const incoming = request.headers()
    const meta = { request_id: incoming['x-request-id'], trace_id: incoming['x-trace-id'] }
    expect(request.method()).toBe('GET')
    if (incoming.authorization !== `Bearer ${token}`) {
      await route.fulfill({ status: 401, headers, json: {
        error: { code: 'UNAUTHORIZED', message: 'Authentication required.' }, meta,
      } })
      return
    }
    await route.fulfill({ status: 200, headers, json: { data: user, meta } })
  })
  await page.addInitScript((value) => sessionStorage.setItem('g1_access_token', value), token)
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
    await mockDemoGallery(page)
    let writes = 0
    await mock(page, (action) => { if (action === 'request') writes++; return { data: null } })
    await page.goto('/bookings?demo=1')
    await expect(page.getByRole('heading', { name: 'The Stillwater' })).toBeVisible()
    await expect(page.getByText('Demo listing')).toBeVisible()
    const photos = page.locator('.bk-gallery img')
    await expect(photos).toHaveCount(5)
    await expect.poll(() => photos.evaluateAll((images) =>
      images.every((image) => image.complete && image.naturalWidth > 0))).toBe(true)
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
    expect(await page.locator('.bk-reserve-card').evaluate((card) => getComputedStyle(card).position)).toBe(width > 700 ? 'sticky' : 'static')
    await page.getByRole('button', { name: /View photos/ }).click()
    const gallery = page.getByRole('dialog')
    await expect(gallery).toBeVisible()
    await expect(gallery.getByRole('img')).toHaveAttribute('src', /stillwater-1\.jpg$/)
    await gallery.getByRole('button', { name: 'Next' }).click()
    await expect(gallery.getByRole('img')).toHaveAttribute('src', /stillwater-2\.jpg$/)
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
  let socket, availabilitySocket, state = 'processing', held = false
  let observedHold = 0
  const writes = []
  await page.routeWebSocket('**/ws/bookings?**', (route) => { socket = route })
  await page.routeWebSocket(/\/ws\/properties\/2001\/availability\?/, (route) => { availabilitySocket = route })
  await mock(page, async (action, body, headers) => {
    if (action === 'availability') {
      if (held) observedHold++
      return { data: { unavailable_ranges: [
        { start_date: addDays(today, 1), end_date: start },
        ...(held ? [{ start_date: start, end_date: end }] : []),
      ] } }
    }
    if (action === 'get' && body.property_id) return { data: { ...listing, available_for_dates: !held } }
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
  held = true
  availabilitySocket.send(JSON.stringify({ type: 'availability_changed', property_id: 2001, availability_version: 2 }))
  await expect.poll(() => observedHold).toBeGreaterThan(0)
  await page.getByRole('button', { name: /^Check-in/ }).click()
  const heldDate = page.locator(`[data-day="${start}"]`)
  if (!(await heldDate.count())) await page.getByRole('button', { name: 'Next month' }).click()
  await expect(heldDate).toHaveAttribute('aria-disabled', 'true')
  await page.keyboard.press('Escape')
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


test('live-shaped listing uses Property media and dated availability without an availability route', async ({ page }) => {
  await session(page, 'guest')
  await page.routeWebSocket('**/ws/bookings?**', () => {})
  const media = []
  let writes = 0
  await page.route('**/media/properties/2001/*.jpg', async (route) => {
    media.push(new URL(route.request().url()))
    await route.fulfill({
      contentType: 'image/png',
      body: Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII=', 'base64'),
    })
  })
  await mock(page, (action, body) => {
    if (action === 'availability') return { status: 404, error: { code: 'NOT_FOUND' } }
    if (action === 'request') writes++
    return { data: { ...listing, available_for_dates: body.check_in ? false : undefined,
      photos: [{ position: 2, url: '/media/properties/2001/2.jpg' }, { position: 1, url: '/media/properties/2001/1.jpg' }],
    } }
  })
  await page.goto('/bookings?property_id=2001')
  await expect(page.locator('.bk-gallery img').first()).toHaveAttribute('src', /\/media\/properties\/2001\/1\.jpg$/)
  await expect.poll(() => media.map((url) => url.pathname).sort()).toEqual([
    '/media/properties/2001/1.jpg', '/media/properties/2001/2.jpg',
  ])
  expect(media.every((url) => url.port === '8111')).toBe(true)
  await selectDates(page)
  await expect(page.getByRole('alert')).toHaveText('These nights are unavailable. Choose different dates.')
  await expect(page.getByRole('button', { name: 'Reserve', exact: true })).toBeDisabled()
  expect(writes).toBe(0)
})


test('Property WebSocket changes refresh the open calendar and mark blocked nights', async ({ page }) => {
  await session(page, 'guest')
  await page.routeWebSocket('**/ws/bookings?**', () => {})
  let socket, reads = 0, blocked = false
  await page.routeWebSocket(/\/ws\/properties\/2001\/availability\?/, (route) => { socket = route })
  await mock(page, (action) => {
    if (action === 'availability') {
      reads++
      return { data: { availability_version: blocked ? 2 : 1, unavailable_ranges: blocked
        ? [{ start_date: start, end_date: end }] : [] } }
    }
    return { data: listing }
  })
  await page.goto('/bookings?property_id=2001')
  await expect(page.getByRole('heading', { name: 'Coast House' })).toBeVisible()
  await expect.poll(() => reads).toBeGreaterThan(0)
  await expect.poll(() => Boolean(socket)).toBe(true)
  await page.getByRole('button', { name: /^Check-in/ }).click()
  const day = page.locator(`[data-day="${start}"]`)
  if (!(await day.count())) await page.getByRole('button', { name: 'Next month' }).click()
  await expect(day).not.toHaveAttribute('aria-disabled', 'true')
  blocked = true
  socket.send(JSON.stringify({ type: 'availability_changed', property_id: 2001, availability_version: 2 }))
  await expect(day).toHaveAttribute('aria-disabled', 'true')
})

test('property deletion refreshes the host dashboard and cancellation details', async ({ page }) => {
  await session(page, 'host')
  const otherListing = { ...listing, property_id: 2002, title: 'Second listing' }
  let socket
  let deleted = false
  await page.routeWebSocket('**/ws/bookings?**', (route) => { socket = route })
  await mock(page, (action, body) => {
    if (action === 'byHost') return { data: pageOf(deleted ? [otherListing] : [listing, otherListing]) }
    if (action === 'byProperty') {
      expect(body.property_id).toBe(2001)
      const status = deleted ? 'cancelled' : 'pending_host'
      return { data: pageOf(body.status.includes(status) ? [{ ...item, status }] : []) }
    }
    expect(action).toBe('get')
    return { data: { ...item, status: 'cancelled', cancellation_reason: 'property_deleted',
      status_history: [{ status: 'cancelled', at: new Date().toISOString(), actor_id: 'service:booking-worker' }] } }
  })
  await page.goto('/bookings?view=host&property_id=2001')
  await expect(page.getByRole('heading', { name: 'Jordan' })).toBeVisible()
  await expect(page.getByText('Live updates')).toBeVisible()
  deleted = true
  socket.send(JSON.stringify({
    type: 'reservation_status', reservation_id: reservation, status: 'cancelled',
    previous_status: 'pending_host', reason: 'property_deleted', trace_id: trace,
  }))
  await expect(page.getByRole('option', { name: 'Property 2001' })).toHaveCount(1)
  await expect(page.getByLabel('Your properties')).toHaveValue('2001')
  await expect(page.getByText('No reservations in this view')).toBeVisible()
  await page.getByRole('button', { name: 'Closed', exact: true }).click()
  await page.getByRole('button', { name: 'View details' }).click()
  await expect(page.getByText('The property was deleted.')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Approve', exact: true })).toHaveCount(0)
})

test('logged-out navigation and demo booking work without local JPEGs', async ({ page }) => {
  await page.route('**/booking-demo/*.jpg', (route) => route.fulfill({ status: 404 }))
  await page.goto('/bookings')
  await expect(page.getByRole('heading', { name: 'Find your next stay.' })).toBeVisible()
  await expect(page.locator('.bk-search-art img')).toHaveCount(0)
  await page.getByRole('button', { name: 'Preview a demo stay' }).click()
  await expect(page.getByText('No photos available for this listing.')).toBeVisible()
  await selectDates(page)
  await page.getByRole('button', { name: 'Preview reservation' }).click()
  await expect(page.getByText('Estimate preview only.', { exact: false })).toBeVisible()
  await page.goto('/bookings?property_id=2001')
  await expect(page.getByRole('heading', { name: 'Sign in to continue' })).toBeVisible()
  await expect(page.getByRole('link', { name: 'Open account page' })).toHaveAttribute('href', '/users')
})
