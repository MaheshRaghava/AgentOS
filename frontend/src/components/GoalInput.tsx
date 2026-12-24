import { useState } from 'react'
import { useRunStore } from '../store/runStore'

const API_BASE = import.meta.env.VITE_API_URL || 'http://localhost:8000'

// Show the "server is waking up" message after this many milliseconds
const SLOW_AFTER_MS = 6000

// Each example has a short label that says what the example shows
const EXAMPLE_GOALS = [
  { tag: 'Quick answer',      goal: 'What is a REST API?' },
  { tag: 'Parallel research', goal: 'Compare React, Vue and Angular: pros and cons' },
  { tag: 'Writes and runs code', goal: 'Write a Python function to find all prime numbers up to N using the Sieve of Eratosthenes' },
  { tag: 'Live web data',     goal: 'Who is the richest person in the world right now?' },
]

type FormMessage = { type: 'info' | 'error'; text: string }

export default function GoalInput() {
  const [input, setInput] = useState('')
  const [message, setMessage] = useState<FormMessage | null>(null)
  const [slow, setSlow] = useState(false)
  const { startRun, addLogLine, setLoading, isLoading, runStatus } = useRunStore()

  const isRunning = runStatus === 'running' || runStatus === 'planning'

  async function handleSubmit() {
    const goal = input.trim()
    if (!goal || isRunning || isLoading) return

    setMessage(null)
    setLoading(true)
    addLogLine({ type: 'system', text: `Submitting goal: "${goal}"` })

    // If the server answers slowly (free server asleep), tell the user why
    const slowTimer = window.setTimeout(() => setSlow(true), SLOW_AFTER_MS)

    try {
      const res = await fetch(`${API_BASE}/api/goal`, {
        method:  'POST',
        headers: { 'Content-Type': 'application/json' },
        body:    JSON.stringify({ goal }),
      })

      if (!res.ok) {
        const err = await res.json().catch(() => ({}))
        const msg =
          typeof err.detail === 'string'
            ? err.detail
            : 'Something went wrong. Please check your goal and try again.'

        // 400 = a friendly reply (greeting, unclear goal), not a real error
        if (res.status === 400) {
          setMessage({ type: 'info', text: msg })
          addLogLine({ type: 'system', text: msg })
        } else {
          setMessage({ type: 'error', text: `Could not start the run: ${msg}` })
          addLogLine({ type: 'error', text: `Failed: ${msg}` })
        }
        return
      }

      const data = await res.json()
      startRun(data.run_id)
      addLogLine({ type: 'success', text: `Run started — ID: ${data.run_id}` })

    } catch (e: unknown) {
      const detail = e instanceof Error ? e.message : String(e)
      setMessage({
        type: 'error',
        text: 'Cannot reach the server. If it was idle, wait a minute and try again.',
      })
      addLogLine({ type: 'error', text: `Failed to start run: ${detail}` })
    } finally {
      window.clearTimeout(slowTimer)
      setSlow(false)
      setLoading(false)
    }
  }

  return (
    <div className="goal-input-panel">
      <div className="goal-form">
        <textarea
          className="goal-textarea"
          placeholder="Describe what you want the agents to do..."
          value={input}
          onChange={(e) => setInput(e.target.value)}
          disabled={isRunning}
          rows={3}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) handleSubmit()
          }}
        />

        {message && (
          <p className={`form-message form-message-${message.type}`} role="alert">
            {message.text}
          </p>
        )}

        {slow && (
          <p className="wake-notice" role="status">
            ⏳ The free server may be waking up. The first request can take up to a minute.
          </p>
        )}

        <div className="goal-actions">
          <span className="hint">Ctrl+Enter to run</span>
          <button
            className={`run-btn ${isRunning ? 'running' : ''}`}
            onClick={handleSubmit}
            disabled={isRunning || isLoading}
          >
            {isLoading ? 'Starting...' : isRunning ? '⏳ Running...' : '▶ Run Agents'}
          </button>
        </div>
      </div>

      <div className="examples">
        <p className="examples-label">Try an example:</p>
        <div className="example-pills">
          {EXAMPLE_GOALS.map((ex) => (
            <button
              key={ex.goal}
              className="example-pill"
              onClick={() => {
                setInput(ex.goal)
                setMessage(null)
              }}
              disabled={isRunning}
              title={ex.goal}
            >
              <span className="example-tag">{ex.tag}</span>
              <span className="example-text">{ex.goal}</span>
            </button>
          ))}
        </div>
      </div>
    </div>
  )
}