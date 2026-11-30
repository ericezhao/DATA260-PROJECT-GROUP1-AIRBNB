// Host: my listings (API doc 7.2 byHost, spec 5.2): search/filter own listings, status, edit, delete.
import { useEffect, useMemo, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import FormField from '../../components/FormField.jsx'
import { propertyApi } from '../../services/properties.js'
import { ErrorNotice, Pager, PropertiesNav, Rating, RequireAuth, describeError, money, useDebounced } from './common.jsx'

const STATUSES = ['active', 'draft', 'inactive']

function Listings() {
  const [sp, setSp] = useSearchParams()
  const [text, setText] = useState({ q: sp.get('q') || '', city: sp.get('city') || '' })
  const debounced = useDebounced(text, 400)
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const [confirm, setConfirm] = useState(null)
  const [deleting, setDeleting] = useState(false)
  const [reloadTick, setReloadTick] = useState(0)

  const update = (changes) => {
    const next = new URLSearchParams(sp)
    for (const [k, v] of Object.entries(changes)) {
      if (v === '' || v == null || (Array.isArray(v) && !v.length)) next.delete(k)
      else next.set(k, Array.isArray(v) ? v.join(',') : String(v))
    }
    if (!('page' in changes)) next.delete('page')
    setSp(next)
  }
  useEffect(() => {
    const changes = {}
    for (const k of ['q', 'city']) if ((sp.get(k) || '') !== debounced[k].trim()) changes[k] = debounced[k].trim()
    if (Object.keys(changes).length) update(changes)
  }, [debounced]) // eslint-disable-line react-hooks/exhaustive-deps

  const statuses = (sp.get('status') || '').split(',').filter(Boolean)
  const key = sp.toString()
  const body = useMemo(() => {
    const b = { page: Number(sp.get('page') || 1), page_size: 10 }
    if (sp.get('q')) b.q = sp.get('q')
    if (sp.get('city')) b.city = sp.get('city')
    if (statuses.length) b.status = statuses
    return b
  }, [key]) // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    let live = true
    propertyApi.byHost(body).then((res) => live && (setData(res.data), setError(null)))
      .catch((e) => live && setError(describeError(e)))
    return () => { live = false }
  }, [body, reloadTick])

  async function doDelete() {
    setDeleting(true)
    try {
      await propertyApi.remove(confirm.property_id)
      setConfirm(null)
      setReloadTick((t) => t + 1)
    } catch (e) {
      setConfirm({ ...confirm, error: describeError(e) })
    } finally {
      setDeleting(false)
    }
  }

  const toggleStatus = (s) => update({ status: statuses.includes(s) ? statuses.filter((x) => x !== s) : [...statuses, s] })

  return (
    <>
      <PropertiesNav />
      <section className="card stack">
        <div className="prop-results-head">
          <h1 style={{ margin: 0 }}>My listings</h1>
          <Link className="btn btn-primary" to="/properties/host/new">+ New listing</Link>
        </div>
        <div className="row">
          <FormField label="Search title or description" name="q" value={text.q}
            onChange={(e) => setText({ ...text, q: e.target.value })} error={error?.fields?.q} />
          <FormField label="City" name="city" value={text.city}
            onChange={(e) => setText({ ...text, city: e.target.value })} error={error?.fields?.city} />
          <div className="field"><span className="field-label">Status</span>
            <div className="chips">{STATUSES.map((s) => (
              <button key={s} type="button" className={`chip ${statuses.includes(s) ? 'on' : ''}`}
                aria-pressed={statuses.includes(s)} onClick={() => toggleStatus(s)}>{s}</button>))}</div>
          </div>
        </div>
        <ErrorNotice info={error} />
        {data && <p className="muted">{data.total} listing{data.total === 1 ? '' : 's'}</p>}
        {data && data.items.length === 0 && <div className="empty">No listings match. Create one with “New listing”.</div>}
        {data && data.items.length > 0 && (
          <table className="prop-table">
            <thead><tr><th>Listing</th><th>Status</th><th>Price</th><th>Rating</th><th>Booked nights ahead</th><th>Version</th><th /></tr></thead>
            <tbody>
              {data.items.map((it) => (
                <tr key={it.property_id}>
                  <td><Link to={`/properties/${it.property_id}`}>{it.title}</Link><div className="prop-meta">#{it.property_id}</div></td>
                  <td><span className={`status-pill ${it.status}`}>{it.status}</span></td>
                  <td>{money(it.nightly_price)}</td>
                  <td><Rating rating={it.rating} count={it.review_count} /></td>
                  <td>{it.upcoming_booked_nights}</td>
                  <td>{it.version}</td>
                  <td><div className="actions">
                    <Link className="btn btn-small" to={`/properties/host/${it.property_id}/edit`}>Edit</Link>
                    <Link className="btn btn-small" to={`/properties/host/${it.property_id}/availability`}>Availability</Link>
                    <button className="btn btn-small btn-danger" onClick={() => setConfirm(it)}>Delete</button>
                  </div></td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        {data && <Pager page={data.page} totalPages={data.total_pages} onPage={(p) => update({ page: p })} />}
      </section>

      {confirm && (
        <div className="prop-dialog" role="dialog" aria-modal="true" aria-labelledby="del-title">
          <div className="card stack">
            <h2 id="del-title">Delete “{confirm.title}”?</h2>
            <p className="muted">The listing disappears from search and saved lists. Listings with upcoming held or
              booked dates cannot be deleted.</p>
            <ErrorNotice info={confirm.error} />
            <div className="actions">
              <button className="btn btn-danger" onClick={doDelete} disabled={deleting}>{deleting ? 'Deleting…' : 'Delete listing'}</button>
              <button className="btn" onClick={() => setConfirm(null)}>Cancel</button>
            </div>
          </div>
        </div>
      )}
    </>
  )
}

export default function HostListingsPage() {
  return <RequireAuth roles={['host']}><Listings /></RequireAuth>
}
