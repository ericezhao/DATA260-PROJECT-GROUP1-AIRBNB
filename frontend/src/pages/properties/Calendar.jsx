// Month calendar for availability. Nights are drawn per day: a range [start, end) covers start..end-1.
import { useState } from 'react'
import { isoDate, today } from './common.jsx'

const DOW = ['Su', 'Mo', 'Tu', 'We', 'Th', 'Fr', 'Sa']

export function rangeFor(ranges, iso) {
  return ranges.find((r) => r.start_date <= iso && iso < r.end_date) || null
}

function monthDays(year, month) {
  const first = new Date(year, month, 1)
  const days = []
  for (let i = 0; i < first.getDay(); i++) days.push(null)
  for (let d = 1; d <= new Date(year, month + 1, 0).getDate(); d++) days.push(isoDate(new Date(year, month, d)))
  return days
}

/**
 * ranges: [{start_date, end_date, status, source?, availability_id?}]
 * selStart/selEnd: selected check-in / check-out (selEnd exclusive)
 * dayClass(iso, range) -> extra class; onDayClick(iso, range)
 * isDisabled(iso, range) -> bool
 */
export default function Calendar({ ranges, selStart, selEnd, onDayClick, isDisabled, flash = [], months = 2,
  initialMonth }) {
  const base = initialMonth ? new Date(`${initialMonth}T00:00:00`) : new Date()
  const [offset, setOffset] = useState(0)
  const t = today()
  const shown = Array.from({ length: months }, (_, i) => new Date(base.getFullYear(), base.getMonth() + offset + i, 1))

  return (
    <div>
      <div className="cal-wrap">
        {shown.map((m, idx) => (
          <div className="cal" key={m.toISOString()}>
            <div className="cal-head">
              {idx === 0
                ? <button type="button" className="btn btn-small" aria-label="Previous month" disabled={offset <= 0}
                    onClick={() => setOffset(offset - 1)}>‹</button> : <span />}
              <span>{m.toLocaleString('en-US', { month: 'long', year: 'numeric' })}</span>
              {idx === shown.length - 1
                ? <button type="button" className="btn btn-small" aria-label="Next month" disabled={offset >= 11}
                    onClick={() => setOffset(offset + 1)}>›</button> : <span />}
            </div>
            <div className="cal-grid">
              {DOW.map((d) => <span key={d} className="dow">{d}</span>)}
              {monthDays(m.getFullYear(), m.getMonth()).map((iso, i) => {
                if (!iso) return <span key={`e${i}`} />
                const r = rangeFor(ranges, iso)
                const cls = ['cal-day']
                if (iso < t) cls.push('past')
                if (r) cls.push(r.status, r.source || '')
                if (iso === selStart || (selEnd && iso === selEnd)) cls.push('sel')
                else if (selStart && selEnd && iso > selStart && iso < selEnd) cls.push('inrange')
                if (flash.includes(iso)) cls.push('flash')
                const disabled = iso < t || (isDisabled ? isDisabled(iso, r) : false)
                return (
                  <button type="button" key={iso} className={cls.join(' ')} disabled={disabled}
                    data-date={iso} title={r ? `${iso}: ${r.status}` : iso}
                    onClick={() => onDayClick && onDayClick(iso, r)}>
                    {Number(iso.slice(8))}
                  </button>
                )
              })}
            </div>
          </div>
        ))}
      </div>
    </div>
  )
}
