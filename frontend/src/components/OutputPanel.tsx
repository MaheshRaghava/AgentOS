import { useEffect, useState } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { useRunStore } from '../store/runStore'

function CopyButton({ text }: { text: string }) {
  const [copied, setCopied] = useState(false)

  function handleCopy() {
    navigator.clipboard.writeText(text).then(() => {
      setCopied(true)
      setTimeout(() => setCopied(false), 2000)
    })
  }

  return (
    <button className="code-copy-btn" onClick={handleCopy}>
      {copied ? '✓ Copied' : 'Copy'}
    </button>
  )
}

function CodeBlock({ children, className }: { children?: React.ReactNode; className?: string }) {
  const code = String(children ?? '').replace(/\n$/, '')
  const language = className?.replace('language-', '') ?? ''

  return (
    <div className="code-block-wrapper">
      <div className="code-block-header">
        {language && <span className="code-language">{language}</span>}
        <CopyButton text={code} />
      </div>
      <pre className="code-block-pre">
        <code className={className}>{code}</code>
      </pre>
    </div>
  )
}

// How code is drawn inside the markdown.
// Both the normal view and the full screen view use it, so they always look the same.
const markdownComponents = {
  code({ node, className, children, ...props }: any) {
    const isBlock = className?.startsWith('language-') || String(children).includes('\n')
    if (isBlock) {
      return <CodeBlock className={className}>{children}</CodeBlock>
    }
    // Inline code — no copy button
    return <code className={className} {...props}>{children}</code>
  },
}

function MarkdownView({ text }: { text: string }) {
  return (
    <div className="markdown-body">
      <ReactMarkdown remarkPlugins={[remarkGfm]} components={markdownComponents}>
        {text}
      </ReactMarkdown>
    </div>
  )
}

// Save the answer as a Markdown (.md) file
function downloadMarkdown(text: string) {
  const blob = new Blob([text], { type: 'text/markdown;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = `agentos-answer-${new Date().toISOString().slice(0, 10)}.md`
  document.body.appendChild(link)
  link.click()
  link.remove()
  URL.revokeObjectURL(url)
}

export default function OutputPanel() {
  const { finalOutput, runStatus, goal, logLines } = useRunStore()
  const [outputCopied, setOutputCopied] = useState(false)
  const [isFullscreen, setIsFullscreen] = useState(false)

  // The newest error line from the Agent Log (used when a run fails)
  const lastError = [...logLines].reverse().find((l) => l.type === 'error')?.text

  function copyOutput() {
    navigator.clipboard.writeText(finalOutput).then(() => {
      setOutputCopied(true)
      setTimeout(() => setOutputCopied(false), 2000)
    })
  }

  // While the full screen window is open:
  //  - the Esc key closes it
  //  - the page behind it cannot scroll (important on phones, where the page scrolls)
  useEffect(() => {
    if (!isFullscreen) return

    const previousOverflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'

    function onKeyDown(e: KeyboardEvent) {
      if (e.key === 'Escape') setIsFullscreen(false)
    }
    window.addEventListener('keydown', onKeyDown)

    return () => {
      document.body.style.overflow = previousOverflow
      window.removeEventListener('keydown', onKeyDown)
    }
  }, [isFullscreen])

  // If the output is cleared (for example a new run starts), close the window
  useEffect(() => {
    if (!finalOutput) setIsFullscreen(false)
  }, [finalOutput])

  return (
    <>
      <div className="output-panel">
        <div className="output-header">
          <span className="output-title">Final Output</span>
          {finalOutput && (
            <div className="output-actions">
              <button
                className="dag-expand-btn"
                onClick={() => setIsFullscreen(true)}
                title="Expand to fullscreen"
              >
                ⛶
              </button>
              <button className="copy-output-btn" onClick={copyOutput}>
                {outputCopied ? '✓ Copied' : 'Copy'}
              </button>
              <button
                className="copy-output-btn"
                onClick={() => downloadMarkdown(finalOutput)}
                title="Download as a Markdown (.md) file"
              >
                Download
              </button>
            </div>
          )}
        </div>

        <div className="output-body">
          {!finalOutput && runStatus === 'idle' && (
            <div className="output-empty">
              <p>Final answer will appear here</p>
              <p style={{ fontSize: 12, opacity: 0.5, marginTop: 8 }}>
                Agents will research, analyze, and synthesize a response
              </p>
            </div>
          )}

          {!finalOutput && runStatus !== 'idle' && runStatus !== 'failed' && (
            <div className="output-waiting">
              <div className="spinner" />
              <p>Agents working on: <em>{goal}</em></p>
            </div>
          )}

          {!finalOutput && runStatus === 'failed' && (
            <div className="output-failed" role="alert">
              <p className="output-failed-title">This run did not finish</p>
              <p className="output-failed-text">
                The AI service may be busy, or one step could not be completed.
                Please try again in a minute, or try a shorter goal.
              </p>
              {lastError && (
                <p className="output-failed-detail">{lastError.slice(0, 220)}</p>
              )}
            </div>
          )}

          {finalOutput && <MarkdownView text={finalOutput} />}
        </div>
      </div>

      {/* Full screen window (same look as the Task Graph full screen) */}
      {isFullscreen && finalOutput && (
        <div
          className="dag-fullscreen-overlay"
          onClick={(e) => {
            if (e.target === e.currentTarget) setIsFullscreen(false)
          }}
        >
          <div className="dag-fullscreen-panel" role="dialog" aria-label="Final Output, full screen">
            <div className="dag-fullscreen-header">
              <span className="dag-fullscreen-title">Final Output</span>
              <div className="output-fullscreen-actions">
                <button className="copy-output-btn" onClick={copyOutput}>
                  {outputCopied ? '✓ Copied' : 'Copy'}
                </button>
                <button
                  className="copy-output-btn"
                  onClick={() => downloadMarkdown(finalOutput)}
                  title="Download as a Markdown (.md) file"
                >
                  Download
                </button>
                <button
                  className="dag-fullscreen-close"
                  onClick={() => setIsFullscreen(false)}
                  title="Close (Esc)"
                >
                  ✕
                </button>
              </div>
            </div>

            <div className="output-fullscreen-body">
              <div className="output-fullscreen-content">
                <MarkdownView text={finalOutput} />
              </div>
            </div>
          </div>
        </div>
      )}
    </>
  )
}