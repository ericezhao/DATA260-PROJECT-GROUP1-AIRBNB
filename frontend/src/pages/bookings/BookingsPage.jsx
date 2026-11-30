import { useRef, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { Notice } from './BookingComponents.jsx'
import { loadProperty } from './bookingClient.js'
import { previewProperty } from './bookingFixtures.js'
import { useBookingLive, useBookingQuery, useBookingSession } from './bookingHooks.js'
import PropertyStay from './PropertyStay.jsx'
import { HostDashboard, MyTrips, ReservationAction, ReservationDetails } from './ReservationViews.jsx'
import './booking.css'

function propertyNumber(value) {
  const parsed = Number(value)
  return Number.isSafeInteger(parsed) && parsed > 0 ? parsed : null
}

function StaySearch({ onSearch, onPreview }) {
  const [property, setProperty] = useState('')
  const [photo, setPhoto] = useState('loading')
  return <section className="bk-search">
    <div className="bk-search-art" aria-hidden="true">
      {photo !== 'missing' && <img src="/booking-demo/stillwater-1.jpg" alt="" hidden={photo !== 'loaded'}
        onLoad={() => setPhoto('loaded')} onError={() => setPhoto('missing')} />}
      {photo === 'loaded' && <span>Demo photography</span>}
    </div>
    <div className="bk-search-content">
      <h1>Find your next stay.</h1>
      <p>Open a property by ID to explore the listing and check dates.</p>
      <form onSubmit={(event) => { event.preventDefault(); const id = propertyNumber(property); if (id) onSearch(id) }}>
        <label className="bk-field">Property ID
          <input type="number" min="1" step="1" required value={property} placeholder="Enter property ID"
            onChange={(event) => setProperty(event.target.value)} />
        </label>
        <button type="submit" className="bk-primary">Open listing</button>
      </form>
      <button className="bk-preview-link" type="button" onClick={onPreview}>Preview a demo stay <span aria-hidden="true">↗</span></button>
    </div>
  </section>
}

function BookingWorkspace({ token, role }) {
  const [params, setParams] = useSearchParams()
  const [accepted, setAccepted] = useState(null)
  const [action, setAction] = useState(null)
  const [refresh, setRefresh] = useState(0)
  const [feedback, setFeedback] = useState(null)
  const propertyId = propertyNumber(params.get('property_id'))
  const reservationId = params.get('reservation_id')
  const view = params.get('view') || 'stay'
  const demo = params.get('demo') === '1'
  const viewingReservations = role && ['trips', 'host', 'reservation'].includes(view)
  const live = useBookingLive(token, Boolean(role && (viewingReservations || (!demo && propertyId))))
  const revision = live.revision + refresh
  const source = useRef(null)
  const result = useBookingQuery(!demo && propertyId && role && view === 'stay' && `property:${propertyId}`,
    (signal) => loadProperty(propertyId, signal))

  function navigate(next, extra = {}) {
    setFeedback(null)
    const query = new URLSearchParams()
    if (next !== 'stay') query.set('view', next)
    for (const [key, value] of Object.entries(extra)) if (value) query.set(key, value)
    setParams(query)
  }
  function details(id) {
    source.current = view
    navigate('reservation', { reservation_id: id, from: view, property_id: propertyId })
  }
  function onAccepted(value) {
    setAccepted(value)
    details(value.reservation_id)
  }
  const showAction = (item, verb) => setAction({ item, verb })
  const roleNeeded = (view === 'host' && role !== 'host') || (view === 'trips' && role !== 'guest')
    || (view === 'reservation' && !role) || (view === 'stay' && !demo && propertyId && !role)
  const from = params.get('from') || source.current
  const back = ['trips', 'host'].includes(from) ? from : 'stay'

  return <div className="booking-shell"><div className="bk-frame">
    <header className="bk-header">
      <button type="button" className="bk-brand" onClick={() => navigate('stay')}>
        <span aria-hidden="true">◈</span> Stillpoint
      </button>
      <nav aria-label="Booking navigation">
        <button type="button" aria-current={view === 'stay' ? 'page' : undefined}
          onClick={() => navigate('stay', { property_id: propertyId, demo: demo ? '1' : null })}>Explore stays</button>
        {role !== 'host' && <button type="button" aria-current={view === 'trips' ? 'page' : undefined}
          onClick={() => navigate('trips')}>My trips</button>}
        {role === 'host' && <button type="button" aria-current={view === 'host' ? 'page' : undefined}
          onClick={() => navigate('host')}>Host reservations</button>}
      </nav>
      {viewingReservations && <span className={`bk-connection bk-connection--${live.connection}`} role="status">
        <i aria-hidden="true" />{live.connection === 'live' ? 'Live updates'
          : live.connection === 'unauthorized' ? 'Session needs attention' : 'Checking for updates'}</span>}
    </header>
    {roleNeeded ? <section className="bk-workspace">
      <div className="bk-empty"><h1>{role ? 'This view is for a different account role' : 'Sign in to continue'}</h1>
        <p>{role ? 'Use the Booking view available to your account.' : 'A guest or host account is required for live Booking data.'}</p>
        {!role && <Link className="bk-text-link" to="/users">Open account page</Link>}
        <button type="button" onClick={() => navigate('stay', { demo: '1' })}>Preview a demo stay</button>
      </div>
    </section> : <>
      {view === 'stay' && (demo ? <PropertyStay key="demo" listing={previewProperty()} demo role={role} onAccepted={onAccepted} />
        : result.data ? <PropertyStay key={propertyId} listing={result.data} role={role} token={token} onAccepted={onAccepted} />
          : result.loading ? <Notice>Loading property details…</Notice> : <>
            {result.error && <Notice error>{result.error}</Notice>}
            <StaySearch onSearch={(id) => navigate('stay', { property_id: id })}
              onPreview={() => navigate('stay', { demo: '1' })} />
          </>)}
      {view === 'trips' && <MyTrips revision={revision} onDetails={details} onAction={showAction} />}
      {view === 'host' && <HostDashboard revision={revision} onDetails={details} onAction={showAction}
        propertyId={propertyId} onProperty={(id) => navigate('host', { property_id: id })} />}
      {view === 'reservation' && reservationId && <ReservationDetails id={reservationId} host={role === 'host'}
        accepted={accepted} revision={revision} liveEvent={live.event} onAction={showAction}
        onBack={() => navigate(back, { property_id: back !== 'trips' ? propertyId : null })} />}
      {view === 'reservation' && !reservationId && <Notice error>A reservation ID is required.</Notice>}
    </>}
    {feedback && <Notice>{feedback}</Notice>}
    {action && role && <ReservationAction item={action.item} host={role === 'host'} action={action.verb}
      onClose={() => setAction(null)} onComplete={() => {
        setFeedback(`Reservation ${{ approve: 'approved', decline: 'declined', cancel: 'cancelled' }[action.verb]}.`)
        setAction(null)
        setRefresh((value) => value + 1)
      }} />}
  </div></div>
}

export default function BookingsPage() {
  const { token, role } = useBookingSession()
  return <BookingWorkspace key={role ? token : 'signed-out'} token={token} role={role} />
}
