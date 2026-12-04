// Host: create or edit a listing (API doc 7.1). 422 error.fields are shown on the matching controls;
// a 409 VERSION_CONFLICT offers to reload the latest version (never resubmits automatically).
import { useCallback, useEffect, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import FormField from '../../components/FormField.jsx'
import { AMENITIES, PROPERTY_TYPES, label, mediaUrl, poolKeys, poolUrl, propertyApi } from '../../services/properties.js'
import { ErrorNotice, PropertiesNav, RequireAuth, describeError } from './common.jsx'

const EMPTY = {
  title: '', description: '', property_type: 'apartment',
  line1: '', city: '', state: 'CA', postal_code: '', country: 'USA', lat: '', lng: '',
  capacity: '2', bedrooms: '1', bathrooms: '1', nightly_price: '', cleaning_fee: '0.00', status: 'active',
  amenities: [],
}

function fromProperty(p) {
  return {
    title: p.title, description: p.description, property_type: p.property_type,
    line1: p.address.line1 || '', city: p.address.city, state: p.address.state, postal_code: p.address.postal_code || '',
    country: p.address.country, lat: String(p.location.lat), lng: String(p.location.lng),
    capacity: String(p.capacity), bedrooms: String(p.bedrooms), bathrooms: String(p.bathrooms),
    nightly_price: p.nightly_price, cleaning_fee: p.cleaning_fee, status: p.status, amenities: [...p.amenities],
  }
}

const num = (v) => (String(v).trim() === '' ? null : Number(v))

function toBody(f) {
  return {
    title: f.title.trim(), description: f.description.trim(), property_type: f.property_type,
    address: { line1: f.line1.trim(), city: f.city.trim(), state: f.state.trim().toUpperCase(),
      postal_code: f.postal_code.trim(), country: f.country.trim() || 'USA' },
    location: { lat: num(f.lat), lng: num(f.lng) },
    capacity: num(f.capacity), bedrooms: num(f.bedrooms), bathrooms: num(f.bathrooms),
    amenities: f.amenities, nightly_price: f.nightly_price.trim(), cleaning_fee: f.cleaning_fee.trim() || '0.00',
    currency: 'USD', status: f.status,
  }
}

function Form() {
  const { id } = useParams()
  const editing = Boolean(id)
  const navigate = useNavigate()
  const [form, setForm] = useState(editing ? null : EMPTY)
  const [version, setVersion] = useState(null)
  const [currentPhotos, setCurrentPhotos] = useState([])
  const [photos, setPhotos] = useState(editing ? null : [])     // null = keep current photos
  const [poolType, setPoolType] = useState('apartment')
  const [error, setError] = useState(null)
  const [busy, setBusy] = useState(false)

  const load = useCallback(() => propertyApi.get(Number(id)).then((res) => {
    setForm(fromProperty(res.data))
    setVersion(res.data.version)
    setCurrentPhotos(res.data.photos)
    setPoolType(res.data.property_type)
    setPhotos(null)
    setError(null)
  }).catch((e) => setError(describeError(e))), [id])
  useEffect(() => { if (editing) load() }, [editing, load])

  if (!form) return <><PropertiesNav />{error ? <ErrorNotice info={error} /> : <p className="muted">Loading listing…</p>}</>

  const set = (e) => setForm({ ...form, [e.target.name]: e.target.value })
  const fe = (...keys) => {
    const f = error?.fields
    if (!f) return undefined
    for (const k of keys) {
      const hit = Object.keys(f).find((x) => x === k || x.startsWith(`${k}.`))
      if (hit) return f[hit]
    }
    return undefined
  }
  const toggleAmenity = (a) => setForm({ ...form, amenities: form.amenities.includes(a)
    ? form.amenities.filter((x) => x !== a) : [...form.amenities, a] })
  const picked = photos || []
  const togglePhoto = (key) => setPhotos(picked.includes(key) ? picked.filter((k) => k !== key) : [...picked, key].slice(0, 10))

  async function submit(e) {
    e.preventDefault()
    setBusy(true)
    setError(null)
    try {
      if (editing) {
        const body = { property_id: Number(id), version, ...toBody(form) }
        if (photos !== null) body.photos = photos
        const res = await propertyApi.update(body)
        navigate(`/properties/${id}`, { state: { message: `Saved as version ${res.data.version}.` } })
      } else {
        const res = await propertyApi.create({ ...toBody(form), photos })
        navigate(`/properties/${res.data.property_id}`)
      }
    } catch (err) {
      setError(describeError(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <>
      <PropertiesNav />
      <section className="card">
        <h1>{editing ? 'Edit listing' : 'New listing'}</h1>
        {editing && <p className="muted">Listing #{id} · editing version {version}</p>}
        <form className="form" onSubmit={submit} noValidate>
          <FormField label="Title" name="title" value={form.title} onChange={set} maxLength={120} required
            hint="5-120 characters" error={fe('title')} />
          <FormField label="Description" error={fe('description')}>
            <textarea name="description" value={form.description} onChange={set} maxLength={5000}
              aria-invalid={Boolean(fe('description'))} />
          </FormField>
          <div className="row">
            <FormField label="Property type" error={fe('property_type')}>
              <select name="property_type" value={form.property_type}
                onChange={(e) => { set(e); setPoolType(e.target.value) }}>
                {PROPERTY_TYPES.map((t) => <option key={t} value={t}>{label(t)}</option>)}
              </select>
            </FormField>
            <FormField label="Status" error={fe('status')}>
              <select name="status" value={form.status} onChange={set}>
                {(editing ? ['active', 'draft', 'inactive'] : ['active', 'draft']).map((s) => <option key={s}>{s}</option>)}
              </select>
            </FormField>
          </div>

          <fieldset className="fieldset">
            <legend>Address</legend>
            <FormField label="Street address" name="line1" value={form.line1} onChange={set} error={fe('address.line1')} />
            <div className="row">
              <FormField label="City" name="city" value={form.city} onChange={set} error={fe('address.city')} />
              <FormField label="State" name="state" value={form.state} onChange={set} maxLength={2} error={fe('address.state')} />
              <FormField label="Postal code" name="postal_code" value={form.postal_code} onChange={set} error={fe('address.postal_code')} />
              <FormField label="Country" name="country" value={form.country} onChange={set} error={fe('address.country')} />
            </div>
            <div className="row">
              <FormField label="Latitude" name="lat" inputMode="decimal" value={form.lat} onChange={set} error={fe('location.lat', 'location')} />
              <FormField label="Longitude" name="lng" inputMode="decimal" value={form.lng} onChange={set} error={fe('location.lng')} />
            </div>
          </fieldset>

          <div className="row">
            <FormField label="Guests" name="capacity" type="number" min={1} max={16} value={form.capacity} onChange={set} error={fe('capacity')} />
            <FormField label="Bedrooms" name="bedrooms" type="number" min={0} max={20} value={form.bedrooms} onChange={set} error={fe('bedrooms')} />
            <FormField label="Bathrooms" name="bathrooms" type="number" min={0} max={20} step={0.5} value={form.bathrooms} onChange={set} error={fe('bathrooms')} />
          </div>
          <div className="row">
            <FormField label="Nightly price (USD)" name="nightly_price" inputMode="decimal" value={form.nightly_price}
              onChange={set} hint="10.00 - 10000.00" error={fe('nightly_price')} />
            <FormField label="Cleaning fee (USD)" name="cleaning_fee" inputMode="decimal" value={form.cleaning_fee}
              onChange={set} hint="0.00 - 1000.00" error={fe('cleaning_fee')} />
          </div>

          <div className="field">
            <span className="field-label">Amenities</span>
            <div className="chips">{AMENITIES.map((a) => (
              <button type="button" key={a} className={`chip ${form.amenities.includes(a) ? 'on' : ''}`}
                aria-pressed={form.amenities.includes(a)} onClick={() => toggleAmenity(a)}>{label(a)}</button>))}</div>
            {fe('amenities') && <span className="field-error">{fe('amenities')}</span>}
          </div>

          <fieldset className="fieldset">
            <legend>Photos</legend>
            {editing && photos === null && (
              <>
                <div className="current-photos">
                  {currentPhotos.length ? currentPhotos.map((p) => <img key={p.url} src={mediaUrl(p.url)} alt={`Photo ${p.position}`} />)
                    : <span className="muted">No photos yet.</span>}
                </div>
                <div><button type="button" className="btn btn-small" onClick={() => setPhotos([])}>Choose new photos</button></div>
              </>
            )}
            {photos !== null && (
              <>
                <p className="muted">Click photos in the order they should appear (up to 10). {picked.length} selected.
                  {editing && <> <button type="button" className="btn btn-small" onClick={() => setPhotos(null)}>Keep current photos</button></>}</p>
                <div className="chips">{PROPERTY_TYPES.map((t) => (
                  <button type="button" key={t} className={`chip ${poolType === t ? 'on' : ''}`} onClick={() => setPoolType(t)}>{label(t)}</button>))}</div>
                <div className="pool-grid">
                  {poolKeys(poolType).map((k) => {
                    const pos = picked.indexOf(k)
                    return (
                      <button type="button" key={k} className={`pool-item ${pos >= 0 ? 'on' : ''}`} aria-pressed={pos >= 0}
                        onClick={() => togglePhoto(k)} title={k}>
                        <img src={poolUrl(k)} alt={k} loading="lazy" />
                        {pos >= 0 && <span className="num">{pos + 1}</span>}
                      </button>
                    )
                  })}
                </div>
              </>
            )}
            {fe('photos') && <span className="field-error">{fe('photos')}</span>}
          </fieldset>

          <ErrorNotice info={error} onReload={editing ? load : undefined} />
          <div className="actions">
            <button className="btn btn-primary" disabled={busy}>{busy ? 'Saving…' : editing ? 'Save changes' : 'Create listing'}</button>
            <Link className="btn" to="/properties/host">Cancel</Link>
          </div>
        </form>
      </section>
    </>
  )
}

export default function ListingFormPage() {
  return <RequireAuth roles={['host']}><Form /></RequireAuth>
}
