import assert from 'node:assert/strict'
import test from 'node:test'
import { addDays, createActionKey, eligibleToCancel, estimate, nightsBetween, validateStay } from '../bookingDomain.js'
import { connectBooking } from '../bookingLive.js'

const today = '2028-02-28'
const stay = { checkIn: today, checkOut: '2028-03-02', capacity: 4, guests: 2, today }

test('calendar date arithmetic covers February, leap day and DST', () => {
  assert.equal(addDays(today, 1), '2028-02-29')
  assert.equal(nightsBetween(today, '2028-03-02'), 3)
  assert.equal(nightsBetween('2027-03-13', '2027-03-15'), 2)
  assert.equal(nightsBetween('2027-11-06', '2027-11-08'), 2)
  assert.equal(nightsBetween('2027-02-29', '2027-03-02'), 0)
})

test('past, reversed and overlong stays and excess guests are rejected', () => {
  assert.match(validateStay({ ...stay, checkIn: '2028-02-27' }), /today/)
  assert.match(validateStay({ ...stay, checkOut: today }), /after/)
  assert.match(validateStay({ ...stay, checkOut: addDays(today, 31) }), /30 nights/)
  assert.equal(validateStay({ ...stay, checkOut: addDays(today, 30) }), '')
  assert.match(validateStay({ ...stay, guests: 5 }), /1–4/)
  assert.match(validateStay({ ...stay, guests: 0 }), /1–4/)
})

test('occupied nights can be checkout boundaries but cannot overlap a stay', () => {
  const blocked = [{ start_date: '2028-03-02', end_date: '2028-03-05' }]
  assert.equal(validateStay({ ...stay, blocked }), '')
  assert.match(validateStay({ ...stay, checkOut: '2028-03-03', blocked }), /unavailable/)
})

test('price estimate uses exact cents, including half-up service-fee rounding', () => {
  assert.deepEqual(estimate('175.00', '60.00', 2), {
    subtotal: 35000n, cleaningFee: 6000n, serviceFee: 3500n, total: 44500n,
  })
  assert.deepEqual(estimate('0.05', '0.00', 1), {
    subtotal: 5n, cleaningFee: 0n, serviceFee: 1n, total: 6n,
  })
})

test('matching retries keep a key and trace, changed or completed actions do not', () => {
  let next = 0
  const keys = createActionKey(() => ++next)
  const attempt = keys.forBody({ guest_count: 2 })
  assert.equal(keys.forBody({ guest_count: 2 }), attempt)
  assert.notEqual(keys.forBody({ guest_count: 3 }).key, attempt.key)
  keys.reset()
  assert.notEqual(keys.forBody({ guest_count: 2 }).trace, attempt.trace)
})

test('cancellation window closes on check-in and only allows eligible statuses', () => {
  assert.equal(eligibleToCancel('pending_host', '2028-02-29', today), true)
  assert.equal(eligibleToCancel('approved', today, today), false)
  assert.equal(eligibleToCancel('processing', '2028-02-29', today), false)
})

test('socket reconnect, status handling and logout share one active connection', () => {
  const sockets = []
  class FakeSocket {
    constructor() { this.readyState = 1; sockets.push(this) }
    close() { this.readyState = 3; this.onclose?.({ code: 1000 }) }
  }
  const states = [], events = [], jobs = []
  let token = 'session', refreshes = 0
  const stop = connectBooking({
    token, readToken: () => token, address: () => 'ws://booking.example/ws/bookings',
    onState: (state) => states.push(state), onRefresh: () => ++refreshes, onEvent: (event) => events.push(event.status),
    Socket: FakeSocket, schedule: (fn, wait) => jobs.push({ fn, wait }), cancel: () => {},
  })
  sockets[0].onopen()
  sockets[0].onmessage({ data: JSON.stringify({
    type: 'reservation_status', reservation_id: 'id', status: 'pending_host',
  }) })
  sockets[0].readyState = 3
  sockets[0].onclose({ code: 1006 })
  assert.equal(states.at(-1), 'polling')
  assert.equal(jobs[0].wait, 1000)
  jobs[0].fn()
  sockets[1].onopen()
  assert.equal(refreshes, 2)
  assert.deepEqual(events, ['pending_host'])
  token = ''
  sockets[1].close()
  assert.equal(jobs.length, 1)
  stop()
})

test('expired socket authorization stops reconnecting', () => {
  let connection, queued = false, state
  class FakeSocket {
    constructor() { connection = this; this.readyState = 1 }
    close() {}
  }
  const stop = connectBooking({
    token: 'session', readToken: () => 'session', address: () => 'ws://booking.example',
    onState: (value) => { state = value }, onRefresh: () => {}, onEvent: () => {},
    Socket: FakeSocket, schedule: () => { queued = true }, cancel: () => {},
  })
  connection.onclose({ code: 4401 })
  assert.equal(state, 'unauthorized')
  assert.equal(queued, false)
  stop()
})
