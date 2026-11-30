// Shared pieces for the Property & Search pages.
import { useEffect, useState } from 'react'
import { Navigate, NavLink, useLocation } from 'react-router-dom'
import { useAuth } from '../../context/AuthContext.jsx'
import { getErrorInfo } from '../../services/api.js'
import './properties.css'

// ---- auth ----
export function RequireAuth({ roles, children }) {
  const { user, loading } = useAuth()
  const location = useLocation()
  if (loading) return <p className="muted">Loading…</p>
  if (!user) return <Navigate to="/login" replace state={{ from: location.pathname + location.search }} />
  if (roles && !roles.includes(user.role)) {
    return (
      <section className="card">
        <h1>Not available for your account</h1>
        <p className="muted">This page is for {roles.join(' / ')} accounts. You are signed in as a {user.role}.</p>
      </section>
    )
  }
  return children
}

export function PropertiesNav() {
  const { user } = useAuth()
  const tabs = [['/properties', 'Search', true]]
  if (user?.role === 'guest') tabs.push(['/properties/saved', 'Saved homes'])
  if (user?.role === 'host') tabs.push(['/properties/host', 'My listings'], ['/properties/host/new', 'New listing'])
  return (
    <nav className="prop-tabs" aria-label="Property pages">
      {tabs.map(([to, text, end]) => (
        <NavLink key={to} to={to} end={Boolean(end) || to === '/properties/host'}
          className={({ isActive }) => (isActive ? 'on' : '')}>{text}</NavLink>
      ))}
    </nav>
  )
}

// ---- helpers ----
export function useDebounced(value, ms = 400) {
  const [v, setV] = useState(value)
  useEffect(() => {
    const t = setTimeout(() => setV(value), ms)
    return () => clearTimeout(t)
  }, [value, ms])
  return v
}

// Local calendar dates as YYYY-MM-DD (no time-zone shifts).
export function isoDate(d) {
  const p = (n) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`
}
export const today = () => isoDate(new Date())
export function addDays(iso, n) {
  const [y, m, d] = iso.split('-').map(Number)
  return isoDate(new Date(y, m - 1, d + n))
}
export function nightsBetween(a, b) {
  const [y1, m1, d1] = a.split('-').map(Number)
  const [y2, m2, d2] = b.split('-').map(Number)
  return Math.round((Date.UTC(y2, m2 - 1, d2) - Date.UTC(y1, m1 - 1, d1)) / 86400000)
}
// [start, end) ranges overlap
export const overlaps = (s1, e1, s2, e2) => s1 < e2 && e1 > s2

export const money = (v) => (v == null ? '—' : `$${Number(v).toLocaleString('en-US', { minimumFractionDigits: 2 })}`)

export function Rating({ rating, count }) {
  if (rating == null) return <span className="muted">New</span>
  return <span className="rating">★ {rating}{count != null && <span className="muted"> ({count})</span>}</span>
}

// ---- errors (API doc 15) ----
// 401 is handled by api.js (token cleared, redirect to /login).
export function describeError(err) {
  const info = getErrorInfo(err)
  if (info.status === 403) {
    info.message = info.code === 'NOT_PROPERTY_OWNER'
      ? 'You do not have permission to change this listing.' : 'Your account is not allowed to do this.'
  }
  return info
}

export function ErrorNotice({ info, onReload }) {
  if (!info) return null
  const conflict = info.status === 409
  return (
    <div className={`alert ${conflict ? 'alert-warn' : 'alert-error'}`} role="alert">
      <strong>{conflict ? 'Conflict: ' : ''}</strong>{info.message}
      {info.fields?.current_version != null && <span> (current version {info.fields.current_version})</span>}
      {conflict && onReload && <button type="button" className="btn btn-small" onClick={onReload}>Reload latest</button>}
      {info.traceId && <small className="trace"> · trace {info.traceId.slice(0, 8)}</small>}
    </div>
  )
}

export function Pager({ page, totalPages, onPage }) {
  if (!totalPages || totalPages <= 1) return null
  return (
    <div className="pager">
      <button className="btn btn-small" disabled={page <= 1} onClick={() => onPage(page - 1)}>‹ Prev</button>
      <span className="muted">Page {page} of {totalPages}</span>
      <button className="btn btn-small" disabled={page >= totalPages} onClick={() => onPage(page + 1)}>Next ›</button>
    </div>
  )
}
