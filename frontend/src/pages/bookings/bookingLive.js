import { statusLabel } from './bookingDomain.js'

function isBookingStatus(event) {
  return event.type === 'reservation_status' && typeof event.reservation_id === 'string'
    && Object.hasOwn(statusLabel, event.status)
}

export function connectBooking({
  token, readToken, address, onState, onRefresh, onEvent,
  Socket = WebSocket, schedule = setTimeout, cancel = clearTimeout,
  accepts = isBookingStatus, stopCodes = [4401],
}) {
  let socket
  let timer
  let disposed = false
  let attempt = 0
  const active = () => !disposed && readToken() === token

  function retry() {
    if (!active()) return
    onState('polling')
    const delay = Math.min(1000 * 2 ** Math.min(attempt++, 5), 30000)
    timer = schedule(open, delay)
  }

  function open() {
    if (!active()) return
    onState('connecting')
    try {
      socket = new Socket(address(token))
    } catch {
      retry()
      return
    }
    socket.onopen = () => {
      if (!active()) { socket.close(); return }
      attempt = 0
      onState('live')
      onRefresh()
    }
    socket.onmessage = (incoming) => {
      if (!active()) return
      try {
        const event = JSON.parse(incoming.data)
        if (event && accepts(event)) onEvent(event)
      } catch { /* An unreadable notification does not change reservation state. */ }
    }
    socket.onclose = ({ code }) => {
      if (!active()) return
      if (stopCodes.includes(code)) { onState('unauthorized'); return }
      retry()
    }
  }

  open()
  return () => {
    disposed = true
    cancel(timer)
    if (socket && socket.readyState < 2) socket.close()
  }
}
