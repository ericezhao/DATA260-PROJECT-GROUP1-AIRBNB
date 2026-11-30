// Guest/host search (API doc 7.2, spec 5.1). Filters live in the URL; text input is debounced;
// any filter change resets page to 1 (API doc 15).
import { useEffect, useMemo, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import FormField from '../../components/FormField.jsx'
import { AMENITIES, PROPERTY_TYPES, SORTS, label, mediaUrl, propertyApi } from '../../services/properties.js'
import { ErrorNotice, Pager, PropertiesNav, Rating, RequireAuth, describeError, money, nightsBetween, today,
  useDebounced } from './common.jsx'

const TEXT_KEYS = ['location', 'q', 'price_min', 'price_max']
const CITIES = ['San Jose', 'Sunnyvale', 'Cupertino', 'Santa Clara', 'Mountain View', 'Palo Alto']

function listParam(sp, key) {
  return (sp.get(key) || '').split(',').filter(Boolean)
}

export function buildSearchBody(sp) {
  const body = { sort: sp.get('sort') || 'relevance', page: Number(sp.get('page') || 1), page_size: 12 }
  for (const k of TEXT_KEYS) if (sp.get(k)) body[k] = sp.get(k)
  if (sp.get('check_in') && sp.get('check_out')) Object.assign(body, { check_in: sp.get('check_in'), check_out: sp.get('check_out') })
  if (sp.get('guests')) body.guests = Number(sp.get('guests'))
  if (sp.get('min_rating')) body.min_rating = Number(sp.get('min_rating'))
  const types = listParam(sp, 'property_types')
  const amen = listParam(sp, 'amenities')
  if (types.length) body.property_types = types
  if (amen.length) body.amenities = amen
  return body
}

function SearchInner() {
  const [sp, setSp] = useSearchParams()
  const [text, setText] = useState(() => Object.fromEntries(TEXT_KEYS.map((k) => [k, sp.get(k) || ''])))
  const debounced = useDebounced(text, 400)
  const [result, setResult] = useState(null)
  const [cache, setCache] = useState(null)
  const [error, setError] = useState(null)
  const [busy, setBusy] = useState(false)

  // Change one or more URL filters; page goes back to 1 unless the page itself changes.
  const update = (changes) => {
    const next = new URLSearchParams(sp)
    for (const [k, v] of Object.entries(changes)) {
      if (v === '' || v == null || (Array.isArray(v) && !v.length)) next.delete(k)
      else next.set(k, Array.isArray(v) ? v.join(',') : String(v))
    }
    if (!('page' in changes)) next.delete('page')
    setSp(next, { replace: false })
  }

  // debounced text -> URL
  useEffect(() => {
    const changes = {}
    for (const k of TEXT_KEYS) if ((sp.get(k) || '') !== debounced[k].trim()) changes[k] = debounced[k].trim()
    if (Object.keys(changes).length) update(changes)
  }, [debounced]) // eslint-disable-line react-hooks/exhaustive-deps

  const bodyKey = sp.toString()
  const body = useMemo(() => buildSearchBody(sp), [bodyKey]) // eslint-disable-line react-hooks/exhaustive-deps
  const oneDate = Boolean(sp.get('check_in')) !== Boolean(sp.get('check_out'))

  useEffect(() => {
    let live = true
    setBusy(true)
    propertyApi.search(body)
      .then((res) => { if (live) { setResult(res.data); setCache(res.headers['x-cache']); setError(null) } })
      .catch((e) => { if (live) { setError(describeError(e)); setResult(null) } })
      .finally(() => live && setBusy(false))
    return () => { live = false }
  }, [body])

  const types = listParam(sp, 'property_types')
  const amen = listParam(sp, 'amenities')
  const toggle = (key, list, v) => update({ [key]: list.includes(v) ? list.filter((x) => x !== v) : [...list, v] })
  const setTextField = (e) => setText({ ...text, [e.target.name]: e.target.value })
  const fe = (k) => error?.fields?.[k]
  const nights = body.check_in ? nightsBetween(body.check_in, body.check_out) : null
  const detailQuery = body.check_in ? `?check_in=${body.check_in}&check_out=${body.check_out}` : ''

  return (
    <>
      <PropertiesNav />
      <div className="prop-layout">
        <aside className="card prop-filters" aria-label="Filters">
          <h2>Filters</h2>
          <FormField label="Location (city)" name="location" list="prop-cities" value={text.location}
            onChange={setTextField} placeholder="Any city" error={fe('location')} />
          <datalist id="prop-cities">{CITIES.map((c) => <option key={c} value={c} />)}</datalist>
          <FormField label="Keyword" name="q" value={text.q} onChange={setTextField} placeholder="e.g. hot tub, downtown"
            maxLength={100} error={fe('q')} />
          <div className="prop-row2">
            <FormField label="Check-in" name="check_in" type="date" min={today()} value={sp.get('check_in') || ''}
              onChange={(e) => update({ check_in: e.target.value })} error={fe('check_in')} />
            <FormField label="Check-out" name="check_out" type="date" min={sp.get('check_in') || today()}
              value={sp.get('check_out') || ''} onChange={(e) => update({ check_out: e.target.value })}
              error={fe('check_out')} />
          </div>
          {oneDate && <span className="field-hint">Pick both dates to filter by availability.</span>}
          <FormField label="Guests" name="guests" type="number" min={1} max={16} value={sp.get('guests') || ''}
            onChange={(e) => update({ guests: e.target.value })} error={fe('guests')} />
          <div className="prop-row2">
            <FormField label="Min price / night" name="price_min" inputMode="decimal" value={text.price_min}
              onChange={setTextField} placeholder="$" error={fe('price_min')} />
            <FormField label="Max price / night" name="price_max" inputMode="decimal" value={text.price_max}
              onChange={setTextField} placeholder="$" error={fe('price_max')} />
          </div>
          <FormField label="Minimum rating" error={fe('min_rating')}>
            <select value={sp.get('min_rating') || ''} onChange={(e) => update({ min_rating: e.target.value })}>
              <option value="">Any</option>
              {['3.5', '4', '4.5', '4.8'].map((r) => <option key={r} value={r}>{r}+</option>)}
            </select>
          </FormField>
          <div className="field">
            <span className="field-label">Property type</span>
            <div className="chips">
              {PROPERTY_TYPES.map((t) => (
                <button type="button" key={t} className={`chip ${types.includes(t) ? 'on' : ''}`}
                  aria-pressed={types.includes(t)} onClick={() => toggle('property_types', types, t)}>{label(t)}</button>
              ))}
            </div>
          </div>
          <div className="field">
            <span className="field-label">Amenities (all required)</span>
            <div className="chips">
              {AMENITIES.map((a) => (
                <button type="button" key={a} className={`chip ${amen.includes(a) ? 'on' : ''}`}
                  aria-pressed={amen.includes(a)} onClick={() => toggle('amenities', amen, a)}>{label(a)}</button>
              ))}
            </div>
          </div>
          <button type="button" className="btn" onClick={() => {
            setText(Object.fromEntries(TEXT_KEYS.map((k) => [k, ''])))
            setSp(new URLSearchParams())
          }}>Clear all</button>
        </aside>

        <section>
          <div className="prop-results-head">
            <div>
              <strong>{result ? `${result.total} home${result.total === 1 ? '' : 's'}` : 'Searching…'}</strong>
              {result && <span className="prop-meta"> · {result.search_meta.strategy} search, cache {cache},
                {' '}{result.search_meta.query_ms} ms</span>}
              {busy && <span className="prop-meta"> · loading…</span>}
            </div>
            <label className="prop-meta">Sort{' '}
              <select value={body.sort} onChange={(e) => update({ sort: e.target.value })}>
                {SORTS.map(([v, t]) => <option key={v} value={v}>{t}</option>)}
              </select>
            </label>
          </div>
          <ErrorNotice info={error} />
          {result && result.items.length === 0 && <div className="empty">No homes match these filters.</div>}
          <div className="prop-grid">
            {result?.items.map((it) => (
              <Link key={it.property_id} className="prop-card" to={`/properties/${it.property_id}${detailQuery}`}>
                {it.thumbnail_url
                  ? <img src={mediaUrl(it.thumbnail_url)} alt={it.title} loading="lazy" />
                  : <div className="prop-thumb-empty" />}
                <div className="body">
                  <div className="line"><span className="prop-meta">{label(it.property_type)} · {it.city}</span>
                    <Rating rating={it.rating} count={it.review_count} /></div>
                  <h3>{it.title}</h3>
                  <span className="prop-meta">{it.capacity} guests · {it.bedrooms === 0 ? 'studio' : `${it.bedrooms} bedroom${it.bedrooms > 1 ? 's' : ''}`}</span>
                  <div className="line"><span><strong>{money(it.nightly_price)}</strong> night</span>
                    {it.total_before_fees && <span className="muted">{money(it.total_before_fees)} for {nights} night{nights > 1 ? 's' : ''}</span>}
                  </div>
                </div>
              </Link>
            ))}
          </div>
          {result && <Pager page={result.page} totalPages={result.total_pages} onPage={(p) => update({ page: p })} />}
        </section>
      </div>
    </>
  )
}

export default function PropertiesPage() {
  return <RequireAuth><SearchInner /></RequireAuth>
}
