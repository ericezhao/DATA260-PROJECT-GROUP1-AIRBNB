import { useEffect, useRef, useState } from 'react'
import { getToken } from '../../services/api.js'
import { bookingError, propertySocketAddress, socketAddress } from './bookingClient.js'
import { sessionRole } from './bookingDomain.js'
import { connectBooking } from './bookingLive.js'

export function useBookingSession() {
  const [token, setToken] = useState(getToken)
  const [role, setRole] = useState(() => sessionRole(getToken()))
  useEffect(() => {
    function sync() {
      const value = getToken()
      setToken(value)
      setRole(sessionRole(value))
    }
    const timer = window.setInterval(sync, 400)
    window.addEventListener('focus', sync)
    return () => {
      window.clearInterval(timer)
      window.removeEventListener('focus', sync)
    }
  }, [])
  return { token, role }
}

export function useBookingLive(token, enabled) {
  const [state, setState] = useState('idle')
  const [events, setEvents] = useState(null)
  const [revision, setRevision] = useState(0)
  const currentState = useRef('idle')
  useEffect(() => {
    if (!token || !enabled) return
    let lastRefresh = Date.now()
    const refresh = () => {
      lastRefresh = Date.now()
      setRevision((value) => value + 1)
    }
    const stop = connectBooking({
      token, readToken: getToken, address: socketAddress,
      onState: (value) => { currentState.current = value; setState(value) },
      onRefresh: refresh, onEvent: (event) => { setEvents({ token, event }); refresh() },
    })
    const poll = window.setInterval(() => {
      if (getToken() !== token || currentState.current === 'unauthorized') return
      if (Date.now() - lastRefresh >= (currentState.current === 'live' ? 29000 : 5500)) refresh()
    }, 6000)
    return () => { stop(); window.clearInterval(poll) }
  }, [token, enabled])
  const connection = token && enabled ? state : 'idle'
  return { connection, event: events?.token === token ? events.event : null, revision }
}

export function useBookingQuery(key, load, revision = 0) {
  const [result, setResult] = useState({ key: null, data: null, error: null, loading: false })
  useEffect(() => {
    if (!key) return
    const abort = new AbortController()
    setResult((old) => old.key === key
      ? { ...old, loading: true, error: null }
      : { key, data: null, error: null, loading: true })
    load(abort.signal).then(
      (data) => { if (!abort.signal.aborted) setResult({ key, data, error: null, loading: false }) },
      (error) => {
        if (!abort.signal.aborted) setResult((old) => ({ ...old, error: bookingError(error), loading: false }))
      },
    )
    return () => abort.abort()
    // key encodes the identity and parameters of the request.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, revision])
  return key && result.key === key ? result : { data: null, error: null, loading: Boolean(key) }
}

// The Property event can precede the database commit and cache invalidation.
// Refresh the authorized REST view shortly after a push; polling reconciles missed pushes.
export function usePropertyAvailabilityRevision(propertyId, token) {
  const [revision, setRevision] = useState(0)
  useEffect(() => {
    if (!propertyId || !token) return
    let timer
    function requestRefresh() {
      clearTimeout(timer)
      timer = setTimeout(() => {
        if (getToken() === token) setRevision((value) => value + 1)
      }, 500)
    }
    const stop = connectBooking({
      token, readToken: getToken, address: (jwt) => propertySocketAddress(propertyId, jwt),
      onState: () => {}, onRefresh: requestRefresh, onEvent: requestRefresh,
      accepts: (event) => event.type === 'availability_changed' && event.property_id === propertyId
        && Number.isSafeInteger(event.availability_version),
      stopCodes: [4401, 4404],
    })
    const poll = setInterval(requestRefresh, 30000)
    return () => {
      stop()
      clearTimeout(timer)
      clearInterval(poll)
    }
  }, [propertyId, token])
  return revision
}
