import { useRef, useState } from 'react'
import { newIdempotencyKey } from '../../services/api.js'
import { booking, bookingError, loadProperty, property, propertyImages } from './bookingClient.js'
import { addDays, createActionKey, displayMoney, estimate, nightsBetween, todayKey, validateStay } from './bookingDomain.js'
import { DateRangePicker, Gallery, GuestSelector, Notice, PriceBreakdown } from './BookingComponents.jsx'
import { useBookingQuery, usePropertyAvailabilityRevision } from './bookingHooks.js'

function BookingCard({ listing, demo, role, token, onAccepted }) {
  const [dates, setDates] = useState([])
  const [guests, setGuests] = useState(1)
  const [message, setMessage] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [previewed, setPreviewed] = useState(false)
  const guard = useRef(false)
  const action = useRef(createActionKey(newIdempotencyKey))
  const [checkIn, checkOut] = dates
  const today = todayKey()
  const availabilityRevision = usePropertyAvailabilityRevision(demo ? null : listing.property_id, token)
  const availability = useBookingQuery(!demo && token && `${listing.property_id}:${today}`, (signal) =>
    property('availability', { property_id: listing.property_id, start_date: today, end_date: addDays(today, 365) }, { signal }),
  availabilityRevision)
  const blocked = Array.isArray(availability.data?.unavailable_ranges) ? availability.data.unavailable_ranges : []
  const nights = nightsBetween(checkIn, checkOut)
  // Some Property deployments only support availability via a dated detail lookup.
  const selected = { check_in: checkIn, check_out: checkOut }
  const body = { property_id: listing.property_id, ...selected, guest_count: guests, guest_message: message.trim() || null }
  const dateSelection = !demo && token && checkIn >= today && nights >= 1 && nights <= 30
  const selectedAvailability = useBookingQuery(
    dateSelection && `stay:${listing.property_id}:${checkIn}:${checkOut}`,
    (signal) => loadProperty(listing.property_id, signal, selected), availabilityRevision,
  )
  const unavailable = selectedAvailability.data?.available_for_dates === false
  const attempted = !demo && action.current.existing(body)
  const price = estimate(listing.nightly_price, listing.cleaning_fee, nights)
  function updateDates(start, end) {
    setDates([start, end])
    setPreviewed(false)
    setError('')
  }
  async function reserve(event) {
    event.preventDefault()
    if (guard.current) return
    if (!attempted) {
      const invalid = validateStay({ checkIn, checkOut, guests, capacity: listing.capacity, blocked })
      if (invalid) { setError(invalid); return }
    }
    setError('')
    if (demo) { setPreviewed(true); return }
    if (role !== 'guest' || (!attempted && listing.status !== 'active')) return
    guard.current = true
    setBusy(true)
    try {
      let attempt = attempted
      if (!attempt) {
        const verified = await loadProperty(listing.property_id, undefined, selected)
        if (verified.status !== 'active' || verified.capacity < guests) {
          setError('The property or guest capacity has changed. Review your stay and try again.')
          return
        }
        if (verified.available_for_dates !== true) {
          setError(verified.available_for_dates === false
            ? 'These nights are unavailable. Choose different dates.'
            : 'Availability could not be verified. Please try again.')
          return
        }
        attempt = action.current.forBody(body)
      }
      const { key, trace } = attempt
      const accepted = await booking('request', body, { idempotencyKey: key, traceId: trace })
      action.current.reset()
      onAccepted(accepted)
    } catch (failure) { setError(bookingError(failure)) }
    finally { setBusy(false); guard.current = false }
  }

  return <aside className="bk-card bk-reserve-card" aria-labelledby="bk-reserve-title">
    <form onSubmit={reserve}>
      <div className="bk-rate"><div><strong id="bk-reserve-title">{displayMoney(listing.nightly_price)}</strong> <span>/ night</span></div>
        {listing.rating && <span aria-label={`Rated ${listing.rating}`}>★ {listing.rating}</span>}</div>
      <DateRangePicker checkIn={checkIn} checkOut={checkOut} onChange={updateDates} blocked={blocked} invalid={Boolean(error)} />
      <GuestSelector count={guests} capacity={listing.capacity} onChange={(count) => { setGuests(count); setPreviewed(false) }} />
      <p className="bk-card-hint">Up to {listing.capacity} guests{blocked.length > 0 && ' · Unavailable nights are marked'}</p>
      {!demo && role === 'guest' && <label className="bk-message">Message to your host <small>Optional</small>
        <textarea rows="2" maxLength={1000} value={message} onChange={(event) => setMessage(event.target.value)} />
      </label>}
      {price ? <PriceBreakdown {...price} nightly={listing.nightly_price} nights={nights} estimate />
        : <p className="bk-price-placeholder">Select dates to see your estimated total.</p>}
      {unavailable && !attempted && <Notice error>These nights are unavailable. Choose different dates.</Notice>}
      {selectedAvailability.loading && <p className="bk-card-hint" role="status">Checking selected dates…</p>}
      {error && <Notice error>{error}</Notice>}
      {previewed && <Notice>Estimate preview only. Demo stays cannot be reserved.</Notice>}
      <button className="bk-primary bk-reserve-button" type="submit"
        disabled={busy || (!demo && (role !== 'guest' || (!attempted && (listing.status !== 'active' || unavailable))))}>
        {busy ? 'Checking availability…' : demo ? 'Preview reservation' : 'Reserve'}
      </button>
      <p className="bk-card-foot">{demo ? 'Demo prices and photos are illustrative.'
        : !role ? 'A guest account is required to reserve.'
          : role !== 'guest' ? 'Switch to a guest account to reserve.'
            : 'Your stay is approved only after the host accepts.'}</p>
    </form>
  </aside>
}

export default function PropertyStay({ listing, demo, token, role, onAccepted }) {
  const location = [listing.address?.city, listing.address?.state, listing.address?.country].filter(Boolean).join(', ')
  const images = propertyImages(listing, demo)
  return <>
    <div className="bk-listing-heading">
      <div>
        {demo && <span className="bk-demo-label">Demo listing</span>}
        <h1>{listing.title}</h1>
        {location && <p>{location}</p>}
      </div>
      {listing.rating && Number(listing.review_count) > 0 &&
        <div className="bk-rating"><span>★</span><div><strong>{listing.rating}</strong><small>{listing.review_count} reviews</small></div></div>}
    </div>
    <Gallery images={images} title={listing.title} />
    <div className="bk-stay-layout">
      <article className="bk-about">
        <section>
          <h2>{listing.property_type ? listing.property_type.replaceAll('_', ' ') : 'About this stay'}</h2>
          <div className="bk-facts">
            <span>{listing.capacity} guests</span>
            {listing.bedrooms != null && <span>{listing.bedrooms} bedrooms</span>}
            {listing.bathrooms != null && <span>{listing.bathrooms} bathrooms</span>}
          </div>
          {listing.host?.name && <div className="bk-host">
            <div aria-hidden="true">{listing.host.name.slice(0, 1).toUpperCase()}</div>
            <p><strong>Hosted by {listing.host.name}</strong>
              {listing.host.verification_status === 'verified' && <small>Verified host</small>}</p>
          </div>}
          {listing.description && <p className="bk-description">{listing.description}</p>}
        </section>
        {listing.amenities?.length > 0 && <section>
          <h2>What this place offers</h2>
          <ul className="bk-amenities">{listing.amenities.map((amenity) =>
            <li key={amenity}><span aria-hidden="true">◇</span>{amenity.replaceAll('_', ' ')}</li>)}</ul>
        </section>}
      </article>
      <BookingCard listing={listing} demo={demo} token={token} role={role} onAccepted={onAccepted} />
    </div>
  </>
}
