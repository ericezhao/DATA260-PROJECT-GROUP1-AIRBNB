// Host: availability manager (API doc 7.4, spec 13.3). Queue block/unblock changes, save them in one
// atomic request with expected_version; show 409 version conflicts and reservation overlaps.
import { useCallback, useEffect, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { availabilitySocketUrl, propertyApi } from '../../services/properties.js'
import Calendar from './Calendar.jsx'
import { ErrorNotice, PropertiesNav, RequireAuth, addDays, describeError, nightsBetween, overlaps, today } from './common.jsx'

const WINDOW_DAYS = 365

function Manager() {
  const { id } = useParams()
  const propertyId = Number(id)
  const [title, setTitle] = useState('')
  const [avail, setAvail] = useState(null)
  const [pending, setPending] = useState([])
  const [selStart, setSelStart] = useState('')
  const [selEnd, setSelEnd] = useState('')          // exclusive
  const [anchored, setAnchored] = useState(false)   // first night picked, waiting for the last night
  const [note, setNote] = useState('')
  const [picked, setPicked] = useState(null)
  const [error, setError] = useState(null)
  const [message, setMessage] = useState(null)
  const [busy, setBusy] = useState(false)
  const [remoteChange, setRemoteChange] = useState(false)

  const load = useCallback(() => {
    const start = today()
    return Promise.all([
      propertyApi.get(propertyId).then((res) => setTitle(res.data.title)),
      propertyApi.availability(propertyId, start, addDays(start, WINDOW_DAYS)).then((res) => setAvail(res.data)),
    ]).then(() => { setError(null); setRemoteChange(false) }).catch((e) => setError(describeError(e)))
  }, [propertyId])
  useEffect(() => { load() }, [load])

  // Live: booking events (or another tab) change the calendar.
  useEffect(() => {
    const ws = new WebSocket(availabilitySocketUrl(propertyId))
    ws.onmessage = (e) => {
      const msg = JSON.parse(e.data)
      if (msg.type === 'availability_changed') setRemoteChange(msg.availability_version)
    }
    return () => ws.close()
  }, [propertyId])
  useEffect(() => {
    if (remoteChange && avail && remoteChange > avail.availability_version && pending.length === 0) load()
  }, [remoteChange]) // eslint-disable-line react-hooks/exhaustive-deps

  if (!avail) return <><PropertiesNav />{error ? <ErrorNotice info={error} /> : <p className="muted">Loading calendar…</p>}</>

  const ranges = avail.unavailable_ranges
  const pendingBlocks = pending.filter((c) => c.action === 'block')
    .map((c) => ({ start_date: c.start_date, end_date: c.end_date, status: 'blocked', source: 'host', pending: true }))
  const unblocking = new Set(pending.filter((c) => c.action === 'unblock').map((c) => c.availability_id))
  const shown = [...ranges.filter((r) => !unblocking.has(r.availability_id)), ...pendingBlocks]

  function onDayClick(iso, r) {
    setMessage(null)
    if (r && !r.pending) { setPicked(r); setSelStart(''); setSelEnd(''); setAnchored(false); return }
    setPicked(null)
    if (!anchored || iso < selStart) { setSelStart(iso); setSelEnd(addDays(iso, 1)); setAnchored(true); return }
    setSelEnd(addDays(iso, 1))          // last night clicked: range is selStart .. iso (inclusive)
    setAnchored(false)
  }
  const selClash = selStart && ranges.some((r) => (r.status !== 'blocked') && overlaps(selStart, selEnd, r.start_date, r.end_date))

  function queueBlock() {
    setPending([...pending, { action: 'block', start_date: selStart, end_date: selEnd, ...(note.trim() ? { note: note.trim() } : {}) }])
    setSelStart(''); setSelEnd(''); setNote(''); setAnchored(false)
  }
  function queueUnblock(r) {
    setPending([...pending, { action: 'unblock', availability_id: r.availability_id }])
    setPicked(null)
  }

  async function save() {
    setBusy(true)
    setError(null)
    try {
      const res = await propertyApi.updateAvailability(propertyId, avail.availability_version, pending)
      setPending([])
      await load()
      setMessage(`Saved. Calendar is now version ${res.data.availability_version}.`)
    } catch (e) {
      const info = describeError(e)
      if (info.code === 'AVAILABILITY_VERSION_CONFLICT') {
        info.message = 'The calendar changed after you loaded it (a booking or another session). Your changes were not applied. Reload, then re-apply them.'
      } else if (info.code === 'OVERLAPS_RESERVATION') {
        info.message = 'One of the changes touches dates held or booked by a guest. Booking dates can only change through the reservation.'
      }
      setError(info)
    } finally {
      setBusy(false)
    }
  }

  return (
    <>
      <PropertiesNav />
      <section className="card stack">
        <div className="prop-results-head">
          <div>
            <h1 style={{ margin: 0 }}>Availability</h1>
            <p className="muted" style={{ margin: 0 }}><Link to={`/properties/${propertyId}`}>{title}</Link> · calendar version {avail.availability_version}</p>
          </div>
          <Link className="btn" to="/properties/host">Back to my listings</Link>
        </div>
        {remoteChange && remoteChange > avail.availability_version && (
          <div className="alert alert-warn">The calendar was changed elsewhere (version {remoteChange}).
            <button className="btn btn-small" onClick={() => { setPending([]); load() }}>Reload calendar</button></div>
        )}
        <p className="muted">Click a free night to start a range and another night to end it, then add it as a block.
          Click a blocked range to unblock it. Held and booked dates come from guest reservations and cannot be changed here.</p>
        <Calendar ranges={shown} selStart={selStart} selEnd={selEnd ? addDays(selEnd, -1) : ''} onDayClick={onDayClick} months={2} />
        <div className="cal-legend"><span className="l-blocked">Blocked by you</span><span className="l-held">Held (pending request)</span>
          <span className="l-booked">Booked</span><span className="l-sel">Selection</span></div>

        {selStart && (
          <div className="card stack">
            <strong>Block {selStart} to {addDays(selEnd, -1)} ({nightsBetween(selStart, selEnd)} night{nightsBetween(selStart, selEnd) > 1 ? 's' : ''})</strong>
            {selClash && <div className="alert alert-warn">This range overlaps a guest reservation; the server will reject it.</div>}
            <label className="field"><span className="field-label">Note (optional)</span>
              <input value={note} maxLength={200} onChange={(e) => setNote(e.target.value)} placeholder="e.g. Family visit" /></label>
            <div className="actions">
              <button className="btn btn-primary" onClick={queueBlock}>Add block</button>
              <button className="btn" onClick={() => { setSelStart(''); setSelEnd(''); setAnchored(false) }}>Clear selection</button>
            </div>
          </div>
        )}
        {picked && (
          <div className="card stack">
            <strong>{picked.start_date} to {picked.end_date} (end exclusive): {picked.status} · {picked.source}</strong>
            {picked.source === 'host'
              ? <div className="actions"><button className="btn" onClick={() => queueUnblock(picked)}>Unblock these dates</button></div>
              : <span className="muted">This is a guest reservation; it changes only through the booking.</span>}
          </div>
        )}

        <div className="card stack">
          <strong>Pending changes ({pending.length})</strong>
          {pending.length === 0 && <span className="muted">No changes yet.</span>}
          <ul>{pending.map((c, i) => (
            <li key={i}>{c.action === 'block' ? `Block ${c.start_date} → ${c.end_date}${c.note ? ` (${c.note})` : ''}`
              : `Unblock block #${c.availability_id}`}{' '}
              <button className="btn btn-small" onClick={() => setPending(pending.filter((_, j) => j !== i))}>remove</button></li>))}</ul>
          <ErrorNotice info={error} onReload={() => { setPending([]); load() }} />
          {message && <div className="alert alert-ok">{message}</div>}
          <div className="actions">
            <button className="btn btn-primary" disabled={!pending.length || busy} onClick={save}>
              {busy ? 'Saving…' : `Save ${pending.length} change${pending.length === 1 ? '' : 's'}`}</button>
          </div>
        </div>
      </section>
    </>
  )
}

export default function AvailabilityManagerPage() {
  return <RequireAuth roles={['host']}><Manager /></RequireAuth>
}
