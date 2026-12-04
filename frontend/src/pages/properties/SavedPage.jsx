// Saved homes (API doc 7.3): newest first, deleted listings omitted.
import { useCallback, useEffect, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { propertyApi } from '../../services/properties.js'
import { ErrorNotice, Pager, PropertiesNav, Rating, RequireAuth, describeError, money } from './common.jsx'

function Saved() {
  const [sp, setSp] = useSearchParams()
  const page = Number(sp.get('page') || 1)
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)

  const load = useCallback(() => propertyApi.saved(page, 12)
    .then((res) => { setData(res.data); setError(null) })
    .catch((e) => setError(describeError(e))), [page])
  useEffect(() => { load() }, [load])

  async function unsave(id) {
    try {
      await propertyApi.unsave(id)
    } catch (e) {
      const info = describeError(e)
      if (info.code !== 'SAVED_PROPERTY_NOT_FOUND') return setError(info)
    }
    load()
  }

  return (
    <>
      <PropertiesNav />
      <section className="card">
        <h1>Saved homes</h1>
        <ErrorNotice info={error} />
        {data && data.items.length === 0 && (
          <div className="empty">Nothing saved yet. <Link to="/properties">Find a place</Link> and tap ♡ Save.</div>
        )}
        {data && data.items.length > 0 && (
          <table className="prop-table">
            <thead><tr><th>Home</th><th>City</th><th>Price</th><th>Rating</th><th>Saved</th><th /></tr></thead>
            <tbody>
              {data.items.map((it) => (
                <tr key={it.property_id}>
                  <td><Link to={`/properties/${it.property_id}`}>{it.title}</Link></td>
                  <td>{it.city}</td>
                  <td>{money(it.nightly_price)}</td>
                  <td><Rating rating={it.rating} /></td>
                  <td className="muted">{new Date(it.saved_at).toLocaleDateString()}</td>
                  <td><button className="btn btn-small" onClick={() => unsave(it.property_id)}>Remove</button></td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        {data && <Pager page={data.page} totalPages={data.total_pages}
          onPage={(p) => setSp(new URLSearchParams({ page: String(p) }))} />}
      </section>
    </>
  )
}

export default function SavedPage() {
  return <RequireAuth roles={['guest']}><Saved /></RequireAuth>
}
