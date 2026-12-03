import { useEffect, useId, useRef, useState } from 'react'
import {
  addDays, dateKey, dateLabel, displayMoney, isBlocked, nightsBetween, parseDate, statusLabel, todayKey,
} from './bookingDomain.js'

export function StatusBadge({ status }) {
  return <span className={`bk-status bk-status--${status}`}><i aria-hidden="true" />{statusLabel[status] ?? status}</span>
}

export function Notice({ children, error = false }) {
  return <div className={`bk-notice${error ? ' bk-notice--error' : ''}`} role={error ? 'alert' : 'status'}>{children}</div>
}

export function Modal({ title, onClose, children }) {
  const dialog = useRef(null)
  const label = useId()
  useEffect(() => {
    const element = dialog.current
    element.showModal()
    return () => element.close()
  }, [])
  return <dialog ref={dialog} className="bk-dialog" aria-labelledby={label} onCancel={(event) => {
    event.preventDefault()
    onClose()
  }}>
    <header><h2 id={label}>{title}</h2><button type="button" onClick={onClose} aria-label="Close dialog">×</button></header>
    {children}
  </dialog>
}

export function Gallery({ images, title }) {
  const [open, setOpen] = useState(null)
  const [failed, setFailed] = useState([])
  const available = images.filter(({ src }) => !failed.includes(src))
  const gallery = available.slice(0, 5)
  return <>
    {gallery.length ? <div className={`bk-gallery bk-gallery--${gallery.length}`}>
      {gallery.map((image, index) => <button type="button" key={image.src} onClick={() => setOpen(index)}
        aria-label={`View photo ${index + 1}: ${image.alt}`}>
        <img src={image.src} alt={image.alt} onError={() => setFailed((items) => [...items, image.src])} />
      </button>)}
      <button className="bk-all-photos" type="button" onClick={() => setOpen(0)}>▦ &nbsp; View photos</button>
    </div> : <div className="bk-no-photo"><span aria-hidden="true">▧</span><p>No photos available for this listing.</p></div>}
    {open !== null && available.length > 0 && <Modal title={title} onClose={() => setOpen(null)}>
      <img className="bk-modal-photo" src={available[open % available.length].src}
        alt={available[open % available.length].alt} />
      <div className="bk-pagination">
        <button type="button" disabled={open === 0} onClick={() => setOpen(open - 1)}>Previous</button>
        <span>{open + 1} / {available.length}</span>
        <button type="button" disabled={open >= available.length - 1} onClick={() => setOpen(open + 1)}>Next</button>
      </div>
    </Modal>}
  </>
}

function monthStart(key) {
  return `${key.slice(0, 7)}-01`
}

export function DateRangePicker({ checkIn, checkOut, blocked, onChange, invalid }) {
  const [editing, setEditing] = useState(null)
  const [cursor, setCursor] = useState(todayKey)
  const calendar = useRef(null)
  const triggers = useRef({})
  const label = useId()
  const today = todayKey()
  const first = monthStart(cursor)
  const firstDate = parseDate(first)
  const month = firstDate.toLocaleDateString('en-US', { month: 'long', year: 'numeric' })
  const start = addDays(first, -firstDate.getDay())
  const dates = Array.from({ length: 42 }, (_, index) => addDays(start, index))
  const disabled = (day) => {
    if (editing === 'checkIn') return day < today || isBlocked(day, blocked)
    return !checkIn || day <= checkIn || nightsBetween(checkIn, day) > 30
      || blocked.some(({ start_date, end_date }) => checkIn < end_date && day > start_date)
  }
  useEffect(() => {
    if (editing) calendar.current?.querySelector(`[data-day="${cursor}"]`)?.focus()
  }, [cursor, editing])
  function open(field) {
    if (editing === field) { setEditing(null); return }
    setCursor(field === 'checkIn' ? checkIn || today : checkOut || (checkIn ? addDays(checkIn, 1) : today))
    setEditing(field)
  }
  function moveMonth(delta) {
    const date = parseDate(first)
    date.setMonth(date.getMonth() + delta)
    setCursor(dateKey(date))
  }
  function select(day) {
    if (disabled(day)) return
    if (editing === 'checkIn') {
      const retained = checkOut && day < checkOut && nightsBetween(day, checkOut) <= 30
        && !blocked.some(({ start_date, end_date }) => day < end_date && checkOut > start_date)
      onChange(day, retained ? checkOut : '')
      if (!retained) {
        setEditing('checkOut')
        setCursor(addDays(day, 1))
        return
      }
    } else onChange(checkIn, day)
    setEditing(null)
    triggers.current[editing]?.focus()
  }

  return <div className="bk-date">
    <div className="bk-date-fields" aria-invalid={invalid || undefined}>
      {Object.entries({ checkIn: 'Check-in', checkOut: 'Checkout' }).map(([field, text]) =>
        <button type="button" key={field} ref={(button) => { triggers.current[field] = button }}
          onClick={() => open(field)} aria-expanded={editing === field}
          aria-controls={editing === field ? label : undefined} disabled={field === 'checkOut' && !checkIn}>
          <span>{text}</span><strong>{dateLabel(field === 'checkIn' ? checkIn : checkOut)}</strong>
        </button>)}
    </div>
    {editing && <div className="bk-calendar" id={label} ref={calendar} aria-label={`Choose ${editing === 'checkIn' ? 'check-in' : 'checkout'}`}
      onKeyDown={(event) => {
        if (event.key === 'Escape') {
          setEditing(null)
          triggers.current[editing]?.focus()
        }
      }}>
      <div className="bk-calendar-month">
        <button type="button" onClick={() => moveMonth(-1)} aria-label="Previous month"
          disabled={first <= monthStart(today)}>‹</button>
        <strong aria-live="polite">{month}</strong>
        <button type="button" onClick={() => moveMonth(1)} aria-label="Next month">›</button>
      </div>
      <div className="bk-calendar-grid">
        {['Su', 'Mo', 'Tu', 'We', 'Th', 'Fr', 'Sa'].map((day) => <span key={day} aria-hidden="true">{day}</span>)}
        {dates.map((day) => <button key={day} data-day={day} type="button" tabIndex={cursor === day ? 0 : -1}
          className={day.slice(0, 7) === first.slice(0, 7) ? undefined : 'bk-calendar-outside'}
          aria-label={`${dateLabel(day, true)}${disabled(day) ? ', unavailable' : ''}`}
          aria-disabled={disabled(day) || undefined} aria-pressed={day === checkIn || day === checkOut}
          onClick={() => select(day)} onKeyDown={(event) => {
            const offset = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7 }[event.key]
            if (offset) {
              event.preventDefault()
              setCursor(addDays(day, offset))
            }
          }}>{Number(day.slice(-2))}</button>)}
      </div>
    </div>}
  </div>
}

export function GuestSelector({ count, capacity, onChange }) {
  return <div className="bk-guests">
    <div><span>Guests</span><strong>{count} {count === 1 ? 'guest' : 'guests'}</strong></div>
    <div className="bk-stepper">
      <button type="button" aria-label="Remove guest" disabled={count <= 1} onClick={() => onChange(count - 1)}>−</button>
      <button type="button" aria-label="Add guest" disabled={count >= capacity} onClick={() => onChange(count + 1)}>+</button>
    </div>
  </div>
}

export function PriceBreakdown({ subtotal, cleaningFee, serviceFee, total, nightly, nights, estimate = false }) {
  return <dl className="bk-price">
    <div><dt>{displayMoney(nightly)} × {nights} {nights === 1 ? 'night' : 'nights'}</dt><dd>{displayMoney(subtotal)}</dd></div>
    <div><dt>Cleaning fee</dt><dd>{displayMoney(cleaningFee)}</dd></div>
    <div><dt>Service fee <small>(10%)</small></dt><dd>{displayMoney(serviceFee)}</dd></div>
    <div className="bk-price-total"><dt>{estimate ? 'Estimated total' : 'Total'} <small>USD</small></dt><dd>{displayMoney(total)}</dd></div>
  </dl>
}

export function Pager({ data, onPage }) {
  if (!data || data.total_pages <= 1) return null
  return <div className="bk-pagination" aria-label="Pagination">
    <button type="button" disabled={data.page <= 1} onClick={() => onPage(data.page - 1)}>Previous</button>
    <span>Page {data.page} of {data.total_pages}</span>
    <button type="button" disabled={data.page >= data.total_pages} onClick={() => onPage(data.page + 1)}>Next</button>
  </div>
}
