import { useRef, useState } from 'react'
import { newIdempotencyKey } from '../../services/api.js'
import { booking, bookingError, property, propertyImages } from './bookingClient.js'
import { createActionKey, dateLabel, displayMoney, eligibleToCancel, statusLabel } from './bookingDomain.js'
import { Modal, Notice, Pager, PriceBreakdown, StatusBadge } from './BookingComponents.jsx'
import { useBookingQuery } from './bookingHooks.js'

const SCOPES = { upcoming: 'Upcoming', past: 'Past', cancelled: 'Cancelled', all: 'All trips' }
const CANCELLATION_REASONS = {
  guest_account_deleted: 'The guest account was deleted.',
  property_deleted: 'The property was deleted.',
}
const HOST_FILTERS = {
  pending: ['pending_host'], approved: ['approved'],
  closed: ['declined', 'cancelled', 'expired', 'rejected'], all: undefined,
}

function DateSpan({ item }) {
  return <>{dateLabel(item.check_in, true)} <span aria-hidden="true">→</span> {dateLabel(item.check_out, true)}</>
}

export function ReservationAction({ item, action, host, onClose, onComplete }) {
  const [reason, setReason] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const guard = useRef(false)
  const keys = useRef(createActionKey(newIdempotencyKey))
  const needsReason = action === 'cancel' && host
  const verb = action[0].toUpperCase() + action.slice(1)
  async function confirm(event) {
    event.preventDefault()
    if (guard.current) return
    const body = { reservation_id: item.reservation_id }
    const value = reason.trim()
    if (action === 'decline' && value) body.reason = value
    if (action === 'cancel' && value) body.cancellation_reason = value
    if (needsReason && !value) { setError('Enter a reason for the cancellation.'); return }
    guard.current = true
    setBusy(true)
    setError('')
    try {
      const { key, trace } = keys.current.forBody(body)
      await booking(action, body, { idempotencyKey: key, traceId: trace })
      onComplete()
    } catch (failure) { setError(bookingError(failure)) }
    finally { guard.current = false; setBusy(false) }
  }
  return <Modal title={`${verb} reservation?`} onClose={() => { if (!guard.current) onClose() }}>
    <form onSubmit={confirm}>
      <p><DateSpan item={item} /></p>
      {action !== 'approve' && <label className="bk-field">
        {action === 'cancel' ? 'Cancellation reason' : 'Decline reason'} {!needsReason && <small>Optional</small>}
        <textarea maxLength={500} required={needsReason} value={reason} onChange={(event) => setReason(event.target.value)} rows="3" />
      </label>}
      {error && <Notice error>{error}</Notice>}
      <div className="bk-dialog-actions">
        <button type="button" onClick={onClose} disabled={busy}>Go back</button>
        <button type="submit" className="bk-primary" disabled={busy}>{busy ? 'Saving…' : `Confirm ${action}`}</button>
      </div>
    </form>
  </Modal>
}

function ReservationCard({ item, host, onDetails, onAction }) {
  const photo = !host && item.property && propertyImages(item.property)[0]
  return <article className="bk-card bk-trip">
    <div className="bk-trip-top">
      {photo && <img className="bk-trip-photo" src={photo.src} alt="" loading="lazy" />}
      <div>
        <h3>{host ? item.guest_name || `Guest ${item.guest_id}` : item.property?.title || `Property ${item.property?.property_id}`}</h3>
        <p><DateSpan item={item} />{host && ` · ${item.guest_count} guests`}</p>
      </div>
      <StatusBadge status={item.status} />
    </div>
    <div className="bk-trip-bottom">
      <strong>{displayMoney(item.total)}</strong>
      <div className="bk-actions">
        <button type="button" onClick={() => onDetails(item.reservation_id)}>View details</button>
        {host && item.status === 'pending_host' && <>
          <button type="button" onClick={() => onAction(item, 'decline')}>Decline</button>
          <button type="button" className="bk-primary" onClick={() => onAction(item, 'approve')}>Approve</button>
        </>}
        {eligibleToCancel(item.status, item.check_in) && <button type="button" onClick={() => onAction(item, 'cancel')}>Cancel</button>}
      </div>
    </div>
  </article>
}

function BookingList({ result, empty, host, onPage, onDetails, onAction }) {
  return <>
    {result.error && <Notice error>{result.error}</Notice>}
    {result.loading && !result.data && <Notice>Loading reservations…</Notice>}
    {result.data?.items.length === 0 && <div className="bk-empty"><h2>{empty}</h2></div>}
    <div className="bk-trip-list">{result.data?.items.map((item) => <ReservationCard key={item.reservation_id}
      item={item} host={host} onDetails={onDetails} onAction={onAction} />)}</div>
    <Pager data={result.data} onPage={onPage} />
  </>
}

export function MyTrips({ revision, onDetails, onAction }) {
  const [scope, setScope] = useState('upcoming')
  const [page, setPage] = useState(1)
  const result = useBookingQuery(`guest:${scope}:${page}`, (signal) => booking('byGuest', {
    scope, page, page_size: 12,
  }, { signal }), revision)
  return <section className="bk-workspace">
    <div className="bk-workspace-heading"><h1>My trips</h1><p>See your reservations and check their status.</p></div>
    <div className="bk-filters" aria-label="Trip filters">{Object.entries(SCOPES).map(([value, label]) =>
      <button type="button" key={value} aria-pressed={scope === value} onClick={() => { setScope(value); setPage(1) }}>{label}</button>
    )}</div>
    <BookingList result={result} empty={`No ${scope === 'all' ? '' : `${scope} `}trips yet`}
      onPage={setPage} onDetails={onDetails} onAction={onAction} />
  </section>
}

export function HostDashboard({ revision, onDetails, onAction, propertyId, onProperty }) {
  const [filter, setFilter] = useState('pending')
  const [page, setPage] = useState(1)
  const [input, setInput] = useState('')
  const owned = useBookingQuery('owned-properties', (signal) =>
    property('byHost', { page: 1, page_size: 100 }, { signal }), revision)
  const listed = owned.data?.items || []
  const selectedUnlisted = propertyId && !listed.some((item) => item.property_id === propertyId)
  const result = useBookingQuery(propertyId && `host:${propertyId}:${filter}:${page}`, (signal) => booking('byProperty', {
    property_id: propertyId, status: HOST_FILTERS[filter], page, page_size: 12,
  }, { signal }), revision)
  function choose(value) {
    const id = Number(value)
    if (Number.isSafeInteger(id) && id > 0) { onProperty(id); setPage(1) }
  }
  return <section className="bk-workspace">
    <div className="bk-workspace-heading"><h1>Host reservations</h1><p>Review requests and manage stays at your properties.</p></div>
    <div className="bk-card bk-host-picker">
      {listed.length > 0 ? <label className="bk-field">Your properties
        <select value={propertyId || ''} onChange={(event) => choose(event.target.value)}>
          <option value="">Select a property</option>
          {selectedUnlisted && <option value={propertyId}>Property {propertyId}</option>}
          {listed.map((item) => <option key={item.property_id} value={item.property_id}>{item.title}</option>)}
        </select>
      </label> : <form onSubmit={(event) => { event.preventDefault(); choose(input) }}>
        <label className="bk-field">Property ID
          <input type="number" min="1" step="1" required value={input} onChange={(event) => setInput(event.target.value)} />
        </label><button type="submit">View reservations</button>
      </form>}
      {owned.loading && <p role="status">Loading your properties…</p>}
      {owned.error && <p>Could not load your property list. Enter a property ID to try directly.</p>}
    </div>
    <div className="bk-filters" aria-label="Host reservation filters">
      {Object.entries({ pending: 'Pending requests', approved: 'Approved', closed: 'Closed', all: 'All reservations' })
        .map(([value, label]) => <button type="button" key={value} aria-pressed={filter === value}
          onClick={() => { setFilter(value); setPage(1) }}>{label}</button>)}
    </div>
    {!propertyId ? <div className="bk-empty"><h2>Select a property</h2></div> : <BookingList host result={result}
      empty="No reservations in this view" onPage={setPage} onDetails={onDetails} onAction={onAction} />}
  </section>
}

function timestamp(value) {
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? '' : new Intl.DateTimeFormat('en-US', {
    dateStyle: 'medium', timeStyle: 'short',
  }).format(date)
}

export function ReservationDetails({ id, accepted, revision, liveEvent, host, onBack, onAction }) {
  const result = useBookingQuery(id, (signal) => booking('get', { reservation_id: id }, { signal }), revision)
  const item = result.data
  const status = item?.status ?? (accepted?.reservation_id === id ? accepted.status : null)
  const eventMatches = liveEvent?.reservation_id === id && liveEvent.status === status
  const cancellationReason = item?.cancellation_reason
  return <section className="bk-workspace">
    <button type="button" className="bk-back" onClick={onBack}>← Back</button>
    <div className="bk-workspace-heading bk-details-heading">
      <div><h1>{item?.property.title || 'Reservation details'}</h1><p className="bk-reservation-id">Reservation {id}</p></div>
      {status && <StatusBadge status={status} />}
    </div>
    {result.error && <Notice error>{result.error}</Notice>}
    {status === 'processing' && <Notice>Request received. We’re checking your stay dates.</Notice>}
    {status === 'pending_host' && <Notice>Your request is awaiting host approval.</Notice>}
    {status === 'approved' && <Notice>Your reservation is approved.</Notice>}
    {status === 'expired' && <Notice>The host did not respond within 24 hours. The dates have been released.</Notice>}
    {status === 'rejected' && <Notice error>{eventMatches && liveEvent.reason === 'DATES_UNAVAILABLE'
      ? 'These dates are no longer available.' : 'This request could not be accepted.'}</Notice>}
    {!status && result.loading && <Notice>Loading reservation…</Notice>}
    {item && <div className="bk-detail-grid">
      <div className="bk-card">
        <h2>Stay details</h2>
        <dl className="bk-details-list">
          <div><dt>Dates</dt><dd><DateSpan item={item} /></dd></div>
          <div><dt>Guests</dt><dd>{item.guest_count}</dd></div>
          <div><dt>Guest ID</dt><dd>{item.guest_id}</dd></div>
          {item.host_id && <div><dt>Host ID</dt><dd>{item.host_id}</dd></div>}
          <div><dt>Requested</dt><dd>{timestamp(item.booking_datetime)}</dd></div>
          {item.guest_message && <div><dt>Guest message</dt><dd>{item.guest_message}</dd></div>}
          {cancellationReason && <div><dt>Cancellation reason</dt><dd>
            {Object.hasOwn(CANCELLATION_REASONS, cancellationReason) ? CANCELLATION_REASONS[cancellationReason] : cancellationReason}
          </dd></div>}
        </dl>
        <div className="bk-actions">
          {host && status === 'pending_host' && <>
            <button type="button" onClick={() => onAction(item, 'decline')}>Decline</button>
            <button type="button" className="bk-primary" onClick={() => onAction(item, 'approve')}>Approve</button>
          </>}
          {eligibleToCancel(status, item.check_in) && <button type="button" onClick={() => onAction(item, 'cancel')}>Cancel reservation</button>}
        </div>
      </div>
      <div className="bk-detail-side">
        <section className="bk-card">
          <h2>Price breakdown</h2>
          {item.price_breakdown ? <PriceBreakdown subtotal={item.price_breakdown.subtotal}
            cleaningFee={item.price_breakdown.cleaning_fee} serviceFee={item.price_breakdown.service_fee}
            total={item.price_breakdown.total} nightly={item.price_breakdown.nightly_price}
            nights={item.price_breakdown.nights} /> : <p>Pricing has not been saved for this reservation yet.</p>}
        </section>
        <section className="bk-card">
          <h2>Status history</h2>
          <ol className="bk-timeline">{item.status_history.map((entry, index) =>
            <li key={`${entry.at}-${index}`}><strong>{statusLabel[entry.status]}</strong>
              <span>{timestamp(entry.at)} · {entry.actor_id}</span></li>)}</ol>
          {!item.status_history.length && <p>No status history yet.</p>}
        </section>
      </div>
    </div>}
  </section>
}
