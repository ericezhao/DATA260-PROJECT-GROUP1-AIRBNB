import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import ServiceStatus from '../../components/ServiceStatus.jsx'
import { ErrorBanner } from '../../components/FormField.jsx'
import { useAuth } from '../../context/AuthContext.jsx'
import { getErrorInfo } from '../../services/api.js'
import {
  loadAiDashboard, loadFunnel, loadGeo, loadGuestDashboard, loadHostDashboard, loadPlatform,
  loadTopProperties, loadTrace, trackUi,
} from '../../services/analytics.js'

const DAY_CHOICES = [7, 30, 90]

function show(value) {
  if (value === null || value === undefined || value === '') return '—'
  return String(value)
}

function Bars({ rows, labelKey, valueKey }) {
  const max = Math.max(1, ...rows.map((row) => Number(row[valueKey]) || 0))
  if (!rows.length) return <p className="muted">No events in this window yet.</p>
  return (
    <div>
      {rows.map((row) => {
        const value = Number(row[valueKey]) || 0
        const width = `${Math.round((value / max) * 100)}%`
        return (
          <div className="bar-row" key={`${row[labelKey]}-${row[valueKey]}`}>
            <span>{row[labelKey]}</span>
            <div className="bar-track"><div className="bar-fill" style={{ width }} /></div>
            <strong>{row[valueKey]}</strong>
          </div>
        )
      })}
    </div>
  )
}

function StatGrid({ items }) {
  return (
    <div className="stats">
      {items.map((item) => (
        <div key={item.label}>
          <strong>{show(item.value)}</strong>
          <span>{item.label}</span>
        </div>
      ))}
    </div>
  )
}

function Days({ days, onChange }) {
  return (
    <div className="segmented" role="group" aria-label="Time window">
      {DAY_CHOICES.map((choice) => (
        <button key={choice} type="button" className={choice === days ? 'on' : ''} onClick={() => onChange(choice)}>
          {choice} days
        </button>
      ))}
    </div>
  )
}

function useLoad(loader, days) {
  const [state, setState] = useState({ loading: true, error: null, data: null })
  useEffect(() => {
    let cancelled = false
    setState((prev) => ({ ...prev, loading: true, error: null }))
    loader(days)
      .then((data) => { if (!cancelled) setState({ loading: false, error: null, data }) })
      .catch((err) => { if (!cancelled) setState({ loading: false, error: getErrorInfo(err), data: null }) })
    return () => { cancelled = true }
  }, [loader, days])
  return state
}

function Panel({ title, state, children }) {
  return (
    <section className="card">
      <h2>{title}</h2>
      {state.loading && <p className="muted">Loading…</p>}
      <ErrorBanner info={state.error} />
      {state.data && children(state.data)}
    </section>
  )
}

function GuestView({ days }) {
  const state = useLoad(loadGuestDashboard, days)
  return (
    <Panel title="Your trips" state={state}>
      {(data) => (
        <>
          <StatGrid items={[
            { label: 'Match score', value: data.average_match_score },
            { label: 'Approved recommendations', value: data.recommendation_approvals?.approved },
            { label: 'Edited', value: data.recommendation_approvals?.edited },
            { label: 'Rejected', value: data.recommendation_approvals?.rejected },
          ]} />
          <h3>Reservation status</h3>
          <Bars
            rows={Object.entries(data.reservation_status_summary || {}).map(([label, value]) => ({ label, value }))}
            labelKey="label" valueKey="value"
          />
          <h3>Bookings</h3>
          <Bars rows={data.bookings_last_30_days || []} labelKey="date" valueKey="count" />
          <h3>Saved properties</h3>
          <table className="data-table">
            <thead><tr><th>Date</th><th>Saved</th><th>Unsaved</th></tr></thead>
            <tbody>
              {(data.saved_property_activity || []).map((row) => (
                <tr key={row.date}>
                  <td>{row.date}</td>
                  <td>{row.saved}</td>
                  <td>{row.unsaved}</td>
                </tr>
              ))}
              {!data.saved_property_activity?.length && <tr><td colSpan="3">No save activity in this window yet.</td></tr>}
            </tbody>
          </table>
        </>
      )}
    </Panel>
  )
}

function HostView({ days }) {
  const dashboard = useLoad(loadHostDashboard, days)
  const funnel = useLoad(loadFunnel, days)
  const top = useLoad(loadTopProperties, days)
  const geo = useLoad(loadGeo, days)
  return (
    <>
      <Panel title="Host dashboard" state={dashboard}>
        {(data) => (
          <>
            <StatGrid items={[
              { label: 'Occupancy', value: data.occupancy_rate },
              { label: 'Avg nightly price', value: data.average_nightly_price },
              { label: 'Reply time (min)', value: data.response_time_minutes },
              { label: 'Reply rate', value: data.response_rate },
            ]} />
            <h3>Funnel</h3>
            <Bars
              rows={Object.entries(data.funnel || {}).map(([label, value]) => ({ label, value }))}
              labelKey="label" valueKey="value"
            />
            <h3>Revenue</h3>
            <Bars rows={(data.revenue_trend || []).map((row) => ({ date: row.date, value: row.revenue }))} labelKey="date" valueKey="value" />
            <h3>Cancellations</h3>
            <Bars
              rows={Object.entries(data.cancellations || {}).map(([label, value]) => ({ label, value }))}
              labelKey="label" valueKey="value"
            />
            <h3>Rating trend</h3>
            <Bars
              rows={(data.rating_trend || []).map((row) => ({ month: row.month, value: row.rating }))}
              labelKey="month" valueKey="value"
            />
          </>
        )}
      </Panel>
      <Panel title="Listing funnel" state={funnel}>
        {(data) => (
          <>
            <Bars rows={data.stages || []} labelKey="stage" valueKey="count" />
            <p className="muted">View to request {data.conversion?.view_to_request} · request to approved {data.conversion?.request_to_approved}</p>
          </>
        )}
      </Panel>
      <Panel title="Top listings by bookings" state={top}>
        {(data) => (
          <table className="data-table">
            <thead><tr><th>Listing</th><th>City</th><th>Bookings</th></tr></thead>
            <tbody>
              {(data.items || []).map((item) => (
                <tr key={item.property_id}>
                  <td>{item.title || item.property_id}</td>
                  <td>{show(item.city)}</td>
                  <td>{item.value}</td>
                </tr>
              ))}
              {!data.items?.length && <tr><td colSpan="3">No bookings in this window yet.</td></tr>}
            </tbody>
          </table>
        )}
      </Panel>
      <Panel title="Bookings by city" state={geo}>
        {(data) => <Bars rows={data.items || []} labelKey="city" valueKey="value" />}
      </Panel>
    </>
  )
}

function TraceLookup() {
  const [traceId, setTraceId] = useState('')
  const [state, setState] = useState({ loading: false, error: null, data: null })

  async function submit(event) {
    event.preventDefault()
    const id = traceId.trim()
    if (!id) return
    setState({ loading: true, error: null, data: null })
    try {
      setState({ loading: false, error: null, data: await loadTrace(id) })
    } catch (err) {
      setState({ loading: false, error: getErrorInfo(err), data: null })
    }
  }

  return (
    <section className="card">
      <h2>Trace lookup</h2>
      <form className="search" onSubmit={submit}>
        <input aria-label="Trace ID" value={traceId} onChange={(e) => setTraceId(e.target.value)} placeholder="trace id" />
        <button className="btn btn-primary" type="submit">Show timeline</button>
      </form>
      {state.loading && <p className="muted">Loading…</p>}
      <ErrorBanner info={state.error} />
      {state.data && (
        <>
          <p className="muted">Duration {state.data.total_duration_ms} ms</p>
          <ol className="timeline">
            {state.data.steps.map((step, index) => (
              <li key={`${step.timestamp}-${step.event_type}-${index}`}>
                <strong>{step.event_type}</strong>
                <span className="muted"> {step.service} · {step.status} · {step.latency_ms ?? '—'} ms · {step.timestamp}</span>
              </li>
            ))}
          </ol>
        </>
      )}
    </section>
  )
}

function AdminView({ days }) {
  const platform = useLoad(loadPlatform, 60)
  const ai = useLoad(loadAiDashboard, days)
  return (
    <>
      <Panel title="Platform" state={platform}>
        {(data) => (
          <>
            <StatGrid items={[
              { label: 'Events / sec', value: data.throughput_per_sec },
              { label: 'Errors', value: data.error_count },
              { label: 'Retries', value: data.retry_count },
              { label: 'Dead letters', value: data.dead_letter_count },
              { label: 'Rejected envelopes', value: data.rejected_envelope_count },
              { label: 'Booking latency ms', value: data.avg_workflow_latency_ms?.booking },
              { label: 'AI debate latency ms', value: data.avg_workflow_latency_ms?.ai_debate },
            ]} />
            <h3>Events by topic</h3>
            <Bars rows={(data.events_by_topic || []).map((row) => ({ label: row.topic, value: row.count }))} labelKey="label" valueKey="value" />
            <h3>Consumer lag</h3>
            <Bars rows={(data.consumer_lag || []).map((row) => ({ label: `${row.group} / ${row.topic}`, value: row.lag }))} labelKey="label" valueKey="value" />
          </>
        )}
      </Panel>
      <Panel title="AI evaluation" state={ai}>
        {(data) => (
          <>
            <StatGrid items={[
              { label: 'Tasks', value: data.tasks },
              { label: 'Challenges', value: data.challenge_count },
              { label: 'Avg disagreement', value: data.avg_disagreement_size },
              { label: 'Dissent rate', value: data.dissent_rate },
              { label: 'Precision@10', value: data.precision_at_10 },
              { label: 'Recall@10', value: data.recall_at_10 },
            ]} />
            <h3>Votes</h3>
            <Bars rows={Object.entries(data.votes || {}).map(([label, value]) => ({ label, value }))} labelKey="label" valueKey="value" />
            <h3>Human approval</h3>
            <Bars
              rows={Object.entries(data.approval_categories || {}).map(([label, value]) => ({ label, value }))}
              labelKey="label" valueKey="value"
            />
            <h3>Agent publication timeline</h3>
            {(data.publication_timeline || []).length === 0 && <p className="muted">No debate events in this window yet.</p>}
            <ol className="timeline">
              {(data.publication_timeline || []).map((step, index) => (
                <li key={`${step.trace_id}-${step.round}-${index}`}>
                  <strong>{step.agent || 'agent'}</strong>
                  <span className="muted"> round {step.round} · {step.ms_from_start} ms · {step.trace_id}</span>
                </li>
              ))}
            </ol>
          </>
        )}
      </Panel>
      <TraceLookup />
    </>
  )
}

export default function AnalyticsPage() {
  const { user, loading } = useAuth()
  const [days, setDays] = useState(30)

  useEffect(() => {
    if (user) trackUi(user, 'ui.dashboard_viewed', { dashboard: 'analytics', role: user.role })
  }, [user])

  return (
    <div className="stack">
      <section className="card">
        <h1>Analytics & Observability</h1>
        <p className="owner">Owner: <strong>Eric Zhao</strong> · Service: <code>analytics-service</code></p>
        <ServiceStatus serviceKey="analytics" />
        <p className="muted">Guest, host, platform and AI figures are computed from ingested events. Nothing on this page is a sample value.</p>
      </section>
      {loading && <p className="muted">Checking session…</p>}
      {!loading && !user && (
        <section className="card">
          <p>Sign in to open the dashboard for your role.</p>
          <Link className="btn btn-primary" to="/login">Sign in</Link>
        </section>
      )}
      {user && (
        <>
          <Days days={days} onChange={setDays} />
          {user.role === 'admin' && <p className="muted">Platform health stays on the last 60 minutes. The AI panel uses the window above.</p>}
          {user.role === 'guest' && <GuestView days={days} />}
          {user.role === 'host' && <HostView days={days} />}
          {user.role === 'admin' && <AdminView days={days} />}
        </>
      )}
    </div>
  )
}
