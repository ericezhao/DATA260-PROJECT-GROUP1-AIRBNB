// Property detail (API doc 7.1/7.4/15, spec 13.4): gallery, details, price estimate, availability calendar
// with live WebSocket updates, save/unsave and "Request to book".
import { useCallback, useEffect, useRef, useState } from 'react'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { useAuth } from '../../context/AuthContext.jsx'
import { availabilitySocketUrl, label, mediaUrl, propertyApi } from '../../services/properties.js'
import Calendar, { rangeFor } from './Calendar.jsx'
import { ErrorNotice, PropertiesNav, Rating, RequireAuth, addDays, describeError, money, nightsBetween, overlaps,
  today } from './common.jsx'

const WINDOW_DAYS = 365

function datesIn(start, end) {
  const out = []
  for (let d = start; d < end; d = addDays(d, 1)) out.push(d)
  return out
}

function useLiveAvailability(propertyId, onMessage, onReconnect) {
  const [connected, setConnected] = useState(false)
  const handler = useRef(onMessage)
  handler.current = onMessage
  const reconnected = useRef(onReconnect)
  reconnected.current = onReconnect
  useEffect(() => {
    let ws = null
    let stopped = false
    let retry = null
    let openedBefore = false
    const open = () => {
      ws = new WebSocket(availabilitySocketUrl(propertyId))
      ws.onopen = () => {
        setConnected(true)
        // Changes made while the socket was down were pushed to nobody: reload them.
        if (openedBefore) reconnected.current?.()
        openedBefore = true
      }
      ws.onmessage = (e) => {
        const receivedAt = Date.now()
        try {
          const msg = JSON.parse(e.data)
          if (msg.type === 'availability_changed') handler.current(msg, receivedAt)
        } catch { /* ignore malformed frames */ }
      }
      ws.onclose = (e) => {
        setConnected(false)
        if (!stopped && e.code !== 4401 && e.code !== 4404) retry = setTimeout(open, 3000)
      }
    }
    open()
    return () => { stopped = true; clearTimeout(retry); ws && ws.close() }
  }, [propertyId])
  return connected
}

function Detail() {
  const { id } = useParams()
  const propertyId = Number(id)
  const { user } = useAuth()
  const navigate = useNavigate()
  const [sp, setSp] = useSearchParams()
  const checkIn = sp.get('check_in') || ''
  const checkOut = sp.get('check_out') || ''
  const [prop, setProp] = useState(null)
  const [error, setError] = useState(null)
  const [avail, setAvail] = useState({ version: null, ranges: [] })
  const [flash, setFlash] = useState([])
  const [live, setLive] = useState(null)
  const [saving, setSaving] = useState(false)
  const [notice, setNotice] = useState(null)

  const loadDetail = useCallback(() => propertyApi.get(propertyId, checkIn, checkOut)
    .then((res) => { setProp(res.data); setError(null) })
    .catch((e) => setError(describeError(e))), [propertyId, checkIn, checkOut])
  useEffect(() => { loadDetail() }, [loadDetail])

  const loadAvailability = useCallback(() => {
    const start = today()
    return propertyApi.availability(propertyId, start, addDays(start, WINDOW_DAYS))
      .then((res) => setAvail({ version: res.data.availability_version, ranges: res.data.unavailable_ranges }))
      .catch(() => {})
  }, [propertyId])
  useEffect(() => { loadAvailability() }, [loadAvailability])

  const connected = useLiveAvailability(propertyId, (msg, receivedAt) => {
    setAvail((prev) => {
      if (prev.version != null && msg.availability_version <= prev.version) return prev
      const before = new Set(prev.ranges.flatMap((r) => datesIn(r.start_date, r.end_date)))
      const nowDates = msg.unavailable_ranges.flatMap((r) => datesIn(r.start_date, r.end_date))
      setFlash(nowDates.filter((d) => !before.has(d)))
      return { version: msg.availability_version, ranges: msg.unavailable_ranges }
    })
    setLive({ latencyMs: Math.max(0, receivedAt - Date.parse(msg.event_timestamp)), at: new Date(receivedAt) })
    loadDetail()
  }, () => { loadAvailability(); loadDetail() })

  const setDates = (ci, co) => {
    const next = new URLSearchParams(sp)
    if (ci) next.set('check_in', ci); else next.delete('check_in')
    if (co) next.set('check_out', co); else next.delete('check_out')
    setSp(next, { replace: true })
  }
  const blockedNight = (iso) => Boolean(rangeFor(avail.ranges, iso))
  const choosingOut = Boolean(checkIn) && !checkOut
  const onDayClick = (iso) => {
    if (!checkIn || checkOut || iso <= checkIn) return setDates(iso, '')
    setDates(checkIn, iso)
  }
  const isDisabled = (iso, r) => {
    if (choosingOut && iso > checkIn) return datesIn(checkIn, iso).some(blockedNight) || nightsBetween(checkIn, iso) > 30
    return Boolean(r)
  }

  const datesChosen = Boolean(checkIn && checkOut)
  const conflictNow = datesChosen && avail.ranges.some((r) => overlaps(checkIn, checkOut, r.start_date, r.end_date))
  const unavailable = datesChosen && (conflictNow || prop?.available_for_dates === false)
  const isGuest = user?.role === 'guest'
  const isOwner = user?.role === 'host' && prop?.host?.host_id === Number(user.id)

  async function toggleSave() {
    setSaving(true)
    setNotice(null)
    try {
      if (prop.is_saved) await propertyApi.unsave(propertyId)
      else await propertyApi.save(propertyId)
      setProp({ ...prop, is_saved: !prop.is_saved })
    } catch (e) {
      const info = describeError(e)
      if (info.code === 'ALREADY_SAVED') setProp({ ...prop, is_saved: true })
      else if (info.code === 'SAVED_PROPERTY_NOT_FOUND') setProp({ ...prop, is_saved: false })
      else setNotice(info)
    } finally {
      setSaving(false)
    }
  }

  if (error) {
    return (<><PropertiesNav /><section className="card"><h1>Property unavailable</h1>
      <ErrorNotice info={error} /><p><Link to="/properties">Back to search</Link></p></section></>)
  }
  if (!prop) return <><PropertiesNav /><p className="muted">Loading property…</p></>

  const photos = prop.photos.map((p) => mediaUrl(p.url))
  const a = prop.address
  return (
    <>
      <PropertiesNav />
      <article className="card">
        <div className="prop-detail-head">
          <div>
            <h1>{prop.title}</h1>
            <div className="muted"><Rating rating={prop.rating} count={prop.review_count} /> · {label(prop.property_type)} ·{' '}
              {a.line1 ? `${a.line1}, ` : ''}{a.city}, {a.state}{a.postal_code ? ` ${a.postal_code}` : ''}
              {prop.status !== 'active' && <> · <span className={`status-pill ${prop.status}`}>{prop.status}</span></>}
            </div>
          </div>
          <div className="actions">
            {isGuest && (
              <button className="btn" onClick={toggleSave} disabled={saving} aria-pressed={prop.is_saved}>
                {prop.is_saved ? '♥ Saved' : '♡ Save'}
              </button>
            )}
            {isOwner && <>
              <Link className="btn" to={`/properties/host/${propertyId}/edit`}>Edit listing</Link>
              <Link className="btn" to={`/properties/host/${propertyId}/availability`}>Manage availability</Link>
            </>}
          </div>
        </div>
        <ErrorNotice info={notice} />

        {photos.length > 0 && (
          <div className={`prop-gallery ${photos.length === 1 ? 'single' : ''}`}>
            <img src={photos[0]} alt={`${prop.title} photo 1`} />
            {photos.length > 1 && <div className="side">
              {photos.slice(1).map((src, i) => <img key={src} src={src} alt={`${prop.title} photo ${i + 2}`} />)}
            </div>}
          </div>
        )}

        <div className="prop-detail">
          <div className="stack">
            <div className="prop-facts">
              <span>{prop.capacity} guests</span>
              <span>{prop.bedrooms === 0 ? 'Studio' : `${prop.bedrooms} bedroom${prop.bedrooms > 1 ? 's' : ''}`}</span>
              <span>{prop.bathrooms} bath{prop.bathrooms === 1 ? '' : 's'}</span>
            </div>
            <p>{prop.description}</p>
            <section>
              <h2>Amenities</h2>
              {prop.amenities.length
                ? <ul className="prop-amenities">{prop.amenities.map((x) => <li key={x}>{label(x)}</li>)}</ul>
                : <p className="muted">No amenities listed.</p>}
            </section>
            <section>
              <h2>Host</h2>
              <p>{prop.host.name || 'Host details unavailable'}
                {prop.host.verification_status && <> <span className={`badge badge-${prop.host.verification_status}`}>
                  {prop.host.verification_status}</span></>}</p>
            </section>
            <section>
              <h2>Availability</h2>
              <p className="muted">{choosingOut ? 'Now pick your check-out date.' : 'Pick check-in, then check-out.'}</p>
              <Calendar ranges={avail.ranges} selStart={checkIn} selEnd={checkOut} onDayClick={onDayClick}
                isDisabled={isDisabled} flash={flash} />
              <div className="cal-legend"><span className="l-blocked">Unavailable</span><span className="l-sel">Your dates</span></div>
              <p className="prop-live" aria-live="polite">
                <span className={`dot ${connected ? 'on' : ''}`} />{connected ? 'Live updates on' : 'Connecting to live updates…'}
                {live && <> · last change received {live.at.toLocaleTimeString()} ({Math.round(live.latencyMs)} ms after the event)</>}
              </p>
            </section>
          </div>

          <aside className="card prop-book" aria-label="Booking">
            <div><span className="prop-price">{money(prop.nightly_price)}</span> <span className="muted">/ night</span></div>
            <div className="prop-row2">
              <label className="field"><span className="field-label">Check-in</span>
                <input type="date" min={today()} value={checkIn} onChange={(e) => setDates(e.target.value, '')} /></label>
              <label className="field"><span className="field-label">Check-out</span>
                <input type="date" min={checkIn ? addDays(checkIn, 1) : today()} value={checkOut}
                  onChange={(e) => setDates(checkIn, e.target.value)} /></label>
            </div>
            {prop.price_estimate && (
              <div className="prop-estimate">
                <span>{money(prop.nightly_price)} × {prop.price_estimate.nights} nights</span><span>{money(prop.price_estimate.subtotal)}</span>
                <span>Cleaning fee</span><span>{money(prop.price_estimate.cleaning_fee)}</span>
                <span className="total">Total before fees</span><span className="total">{money(prop.price_estimate.total_before_fees)}</span>
              </div>
            )}
            {unavailable && (
              <div className="alert alert-error" role="alert">
                {conflictNow && live ? 'These dates were just booked by someone else. Choose other dates.'
                  : 'These dates are not available.'}
              </div>
            )}
            {isGuest && (
              <button className="btn btn-primary" disabled={!datesChosen || unavailable}
                onClick={() => navigate(`/bookings?property_id=${propertyId}&check_in=${checkIn}&check_out=${checkOut}`)}>
                Request to book
              </button>
            )}
            {!datesChosen && <span className="field-hint">Choose dates to see the total.</span>}
            {!isGuest && <span className="field-hint">Sign in as a guest to request a booking.</span>}
          </aside>
        </div>
      </article>
    </>
  )
}

export default function PropertyDetailPage() {
  return <RequireAuth><Detail /></RequireAuth>
}
