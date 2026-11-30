import { useEffect, useState } from 'react'
import { Link, useLocation } from 'react-router-dom'

import FormField, { ErrorBanner } from '../../components/FormField.jsx'
import ServiceStatus from '../../components/ServiceStatus.jsx'
import { useAuth } from '../../context/AuthContext.jsx'
import { API_URLS, api, getErrorInfo, getToken } from '../../services/api.js'

const AI_PATH = '/api/v1/ai'
const textareaStyle = {
  font: 'inherit',
  padding: '0.55rem 0.7rem',
  borderRadius: 8,
  border: '1px solid var(--border)',
  background: 'var(--bg)',
  color: 'var(--fg)',
  resize: 'vertical',
}

export default function AiPage() {
  const { user, loading } = useAuth()
  const location = useLocation()

  if (loading) return <p className="muted">Checking your session…</p>

  if (!user) {
    return (
      <section className="card">
        <h1>Recommendations</h1>
        <p>
          <Link to="/login" state={{ from: location.pathname }}>Sign in</Link>
          {' '}to use recommendations.
        </p>
      </section>
    )
  }

  if (user.role !== 'guest' && user.role !== 'admin') {
    return <p>Recommendations are available to guests and admin reviewers.</p>
  }

  // Clear the displayed task when a different account signs in.
  return <RecommendationPanel key={`${user.role}:${user.id}`} role={user.role} />
}

function RecommendationPanel({ role }) {
  const [taskId, setTaskId] = useState('')
  const [subscription, setSubscription] = useState(null)
  const [task, setTask] = useState(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    if (!subscription) return

    const token = getToken()
    if (!token || !API_URLS.ai) {
      setError('Sign in again or check VITE_AI_API_URL.')
      return
    }

    const url = new URL(
      `${AI_PATH}/tasks/${encodeURIComponent(subscription.taskId)}/stream`,
      API_URLS.ai,
    )
    url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:'
    url.searchParams.set('token', token)

    const socket = new WebSocket(url)
    socket.onmessage = (event) => setTask(JSON.parse(event.data))
    socket.onclose = (event) => {
      if (event.code !== 1000) {
        setError('The stream closed. Check your sign-in and task access, then reopen the task.')
      }
    }

    return () => {
      socket.onmessage = null
      socket.onclose = null
      socket.close()
    }
  }, [subscription])

  function openTask(id) {
    setError('')
    setTask(null)
    setTaskId(id)
    // A new object also lets the user reconnect to the same task.
    setSubscription({ taskId: id })
  }

  async function submitRequest(event) {
    event.preventDefault()
    const body = Object.fromEntries(new FormData(event.currentTarget))
    setBusy(true)
    setError('')

    try {
      const { data } = await api.ai.post(`${AI_PATH}/requests`, body)
      openTask(data.task_id)
    } catch (failure) {
      setError(getErrorInfo(failure).message)
    } finally {
      setBusy(false)
    }
  }

  async function submitDecision(body) {
    setBusy(true)
    setError('')

    try {
      await api.ai.post(`${AI_PATH}/requests/${task.task_id}/decision`, {
        ...body,
        proposal_event_id: task.proposal.event_id,
      }, { traceId: task.trace_id })
      // The WebSocket shows the outcome once the worker applies the decision.
    } catch (failure) {
      setError(getErrorInfo(failure).message)
    } finally {
      setBusy(false)
    }
  }

  const proposal = task?.proposal?.payload
  const canReview = role === 'admin' && task?.can_review &&
    task.status === 'pending_review' && Boolean(proposal)

  return (
    <section className="card">
      <h1>Recommendations</h1>
      <ServiceStatus serviceKey="ai" />

      {role === 'guest' && (
        <form className="form" onSubmit={submitRequest}>
          <FormField label="Stay requirements">
            <textarea name="text" rows={4} style={textareaStyle} required />
          </FormField>
          <div className="row">
            <FormField label="Check-in" name="check_in" type="date" required />
            <FormField label="Check-out" name="check_out" type="date" required />
          </div>
          <div className="actions">
            <button className="btn btn-primary" type="submit" disabled={busy}>
              Start debate
            </button>
          </div>
        </form>
      )}

      <form className="form" onSubmit={(event) => {
        event.preventDefault()
        if (taskId.trim()) openTask(taskId.trim())
      }}>
        <FormField label="Task ID" name="task_id" value={taskId}
          onChange={(event) => setTaskId(event.target.value)} required />
        <div className="actions">
          <button className="btn" type="submit" disabled={busy}>Open task</button>
        </div>
      </form>

      <ErrorBanner info={error ? { message: error } : null} />
      {subscription && !task && !error && <p className="muted">Connecting to the debate…</p>}

      {task && (
        <>
          <h2>Debate timeline</h2>
          <p role="status">Status: {task.status} · Phase: {task.phase}</p>
          <p>Task ID: {task.task_id}</p>
          <p>Trace ID: {task.trace_id}</p>

          {task.plan && (
            <ol aria-label="Debate plan">
              {task.plan.steps.map((step, index) => (
                <li key={index}>{step.name} · {step.agent} · {step.status}</li>
              ))}
            </ol>
          )}

          <ol aria-label="Agent messages">
            {task.messages.map(({ event_id, event_type, payload }) => (
              <li key={event_id}>
                <strong>{payload.agent_id} · {event_type}</strong>
                {payload.ranked_properties && (
                  <p>
                    Ranking: {payload.ranked_properties.map((row) => row.property_id).join(', ') || 'No eligible listings'}
                    {' · '}Confidence: {payload.confidence}
                  </p>
                )}
                {payload.questions && (
                  <ul>
                    {Object.entries(payload.questions).map(([agent, question]) => (
                      <li key={agent}>{agent}: {question}</li>
                    ))}
                  </ul>
                )}
                {payload.answer && <p>{payload.answer}</p>}
                {payload.choice && <p>Vote: {payload.choice} · {payload.reason}</p>}
              </li>
            ))}
          </ol>

          {task.reflection && <p>Reflection: {task.reflection.decision}</p>}

          {proposal && (
            <section>
              <h2>Verdict</h2>
              <p>{proposal.explanation}</p>
              {Object.keys(proposal.review_evidence ?? {}).length > 0 && (
                <section aria-label="Risk evidence">
                  <h3>Risk evidence by property</h3>
                  {Object.entries(proposal.review_evidence).map(([propertyId, evidence]) => (
                    <div key={propertyId}>
                      <h4>{propertyId}</h4>
                      {evidence.length > 0 ? (
                        <ul>
                          {evidence.map((item) => (
                            <li key={item.id}>
                              <strong>{item.kind.replaceAll('_', ' ')}</strong>
                              {' — '}{item.summary}
                            </li>
                          ))}
                        </ul>
                      ) : (
                        <p>No risk reports in this snapshot.</p>
                      )}
                    </div>
                  ))}
                </section>
              )}
              {proposal.limitations?.length > 0 && (
                <ul>{proposal.limitations.map((note) => <li key={note}>{note}</li>)}</ul>
              )}
              {proposal.dissent?.length > 0 && (
                <ul aria-label="Dissent">
                  {proposal.dissent.map((entry) => (
                    <li key={entry.agent_id}>{entry.agent_id}: {entry.vote_reason}</li>
                  ))}
                </ul>
              )}
              <p>Authorized: {task.authorized ? 'Yes' : 'No'}</p>
              {task.decision && (
                <p>
                  Human decision: {task.decision.category ?? task.decision.decision}
                  {task.decision.edited_property_id && ` · Selected ${task.decision.edited_property_id}`}
                </p>
              )}
            </section>
          )}

          {canReview && !task.decision && (
            <ReviewForm key={task.proposal.event_id} proposal={proposal}
              busy={busy} onSubmit={submitDecision} />
          )}

          {canReview && task.decision && (
            <div>
              <p>The decision is saved. If the task stays pending, retry delivery.</p>
              <div className="actions">
                <button
                  className="btn"
                  type="button"
                  disabled={busy}
                  onClick={() => submitDecision({
                    decision: task.decision.decision,
                    edited_property_id: task.decision.edited_property_id ?? null,
                    reason: task.decision.reason,
                  })}
                >
                  {busy ? 'Sending…' : 'Retry delivery'}
                </button>
              </div>
            </div>
          )}
        </>
      )}
    </section>
  )
}

function ReviewForm({ proposal, busy, onSubmit }) {
  const [action, setAction] = useState('approved')
  const [alternate, setAlternate] = useState('')
  const [reason, setReason] = useState('')
  const alternatives = (proposal.ranked_property_ids ?? [])
    .filter((id) => id !== proposal.recommended_property)

  function submit(event) {
    event.preventDefault()
    onSubmit({
      decision: action === 'rejected' ? 'rejected' : 'approved',
      edited_property_id: action === 'edited' ? alternate : null,
      reason: reason.trim(),
    })
  }

  return (
    <form className="form" onSubmit={submit}>
      <FormField label="Decision">
        <select value={action} onChange={(event) => setAction(event.target.value)}>
          <option value="approved">Approve as proposed</option>
          {alternatives.length > 0 && <option value="edited">Approve with an alternate</option>}
          <option value="rejected">Reject</option>
        </select>
      </FormField>

      {action === 'edited' && (
        <FormField label="Alternate property">
          <select required value={alternate} onChange={(event) => setAlternate(event.target.value)}>
            <option value="">Select a property</option>
            {alternatives.map((id) => <option value={id} key={id}>{id}</option>)}
          </select>
        </FormField>
      )}

      <FormField label="Reason">
        <textarea required maxLength={1000} rows={3} value={reason} style={textareaStyle}
          onChange={(event) => setReason(event.target.value)} />
      </FormField>
      <div className="actions">
        <button className="btn btn-primary" type="submit" disabled={busy || !reason.trim()}>
          Record decision
        </button>
      </div>
    </form>
  )
}