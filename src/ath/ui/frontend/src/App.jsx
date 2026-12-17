import React, { useEffect, useMemo, useRef, useState } from 'react'

const api = {
  async get(path) {
    const res = await fetch(path)
    const data = await res.json().catch(() => ({}))
    if (!res.ok || data.ok === false) throw new Error(data.error || data.detail || `Request failed (${res.status})`)
    return data
  },
  async put(path, body) {
    const res = await fetch(path, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
    const data = await res.json().catch(() => ({}))
    if (!res.ok || data.ok === false) throw new Error(data.error || data.detail || `Request failed (${res.status})`)
    return data
  },
  async post(path, body) {
    const res = await fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
    const data = await res.json().catch(() => ({}))
    if (!res.ok || data.ok === false) throw new Error(data.error || data.detail || `Request failed (${res.status})`)
    return data
  },
  async delete(path) {
    const res = await fetch(path, { method: 'DELETE' })
    const data = await res.json().catch(() => ({}))
    if (!res.ok || data.ok === false) throw new Error(data.error || data.detail || `Request failed (${res.status})`)
    return data
  },
}

function Badge({ kind, children }) {
  const cls = { green: 'badge-green', red: 'badge-red', amber: 'badge-amber', blue: 'badge-blue', gray: 'badge-gray' }[kind] || 'badge-gray'
  return <span className={`badge ${cls}`}>{children}</span>
}

function StatusBadge({ status }) {
  const s = String(status || '').toLowerCase()
  if (s === 'passed' || s === 'ok' || s === 'success') return <Badge kind="green">{status}</Badge>
  if (s === 'failed' || s === 'error') return <Badge kind="red">{status}</Badge>
  if (s === 'skipped') return <Badge kind="gray">{status}</Badge>
  if (s === 'draft') return <Badge kind="amber">{status}</Badge>
  if (s === 'dry_run' || s === 'dry-run' || s === 'preview') return <Badge kind="blue">dry-run</Badge>
  return <Badge kind="blue">{status || 'unknown'}</Badge>
}

function Alert({ type = 'info', children }) {
  if (!children) return null
  return <div className={`alert alert-${type}`}>{children}</div>
}

function Empty({ children }) {
  return <div className="empty">{children || 'Nothing here yet.'}</div>
}

function fmtTime(ts) {
  if (!ts) return '-'
  try { return new Date(ts).toLocaleString() } catch { return ts }
}

function short(s, n = 70) {
  if (!s) return ''
  s = String(s)
  return s.length > n ? s.slice(0, n) + '…' : s
}

function JsonBlock({ value, maxHeight = 420 }) {
  const text = typeof value === 'string' ? value : JSON.stringify(value, null, 2)
  return <pre className="code-block" style={{ maxHeight }}>{text}</pre>
}

function useAsync(asyncFn, deps = [], { immediate = true } = {}) {
  const [state, setState] = useState({ loading: immediate, error: null, data: null })
  const run = async (...args) => {
    setState(s => ({ ...s, loading: true, error: null }))
    try {
      const data = await asyncFn(...args)
      setState({ loading: false, error: null, data })
      return data
    } catch (e) {
      setState({ loading: false, error: e.message || String(e), data: null })
      throw e
    }
  }
  useEffect(() => { if (immediate) run() }, deps) // eslint-disable-line
  return { ...state, run, setData: (data) => setState(s => ({ ...s, data })) }
}

function PageHeader({ title, sub, actions }) {
  return (
    <div className="page-header">
      <div>
        <h1 className="page-title">{title}</h1>
        {sub && <p className="page-sub">{sub}</p>}
      </div>
      {actions && <div className="header-actions">{actions}</div>}
    </div>
  )
}

/* ---------------- Dashboard ---------------- */
function DashboardPage() {
  const { loading, error, data, run } = useAsync(() => api.get('/api/reports/dashboard'), [])
  const totals = data?.summary?.totals || {}
  const flows = data?.summary?.flows || []
  const failures = data?.summary?.recent_failures || []
  const impact = data?.impact || {}
  const contracts = data?.summary?.contracts || {}

  const cards = [
    { label: 'Pass rate', value: `${totals.pass_rate ?? 0}%`, sub: `${totals.passed ?? 0}/${totals.runs ?? 0} runs passed`, color: (totals.pass_rate ?? 0) >= 90 ? 'var(--green)' : ((totals.pass_rate ?? 0) >= 70 ? 'var(--amber)' : 'var(--red)') },
    { label: 'Total runs', value: totals.runs ?? 0, sub: `${totals.unique_flows ?? 0} unique flows`, color: 'var(--blue)' },
    { label: 'Failed runs', value: totals.failed ?? 0, sub: 'Needs triage / fix', color: (totals.failed ?? 0) ? 'var(--red)' : 'var(--green)' },
    { label: 'Flaky flows', value: totals.flaky_flows ?? 0, sub: `${totals.flake_rate ?? 0}% flake rate`, color: (totals.flaky_flows ?? 0) ? 'var(--amber)' : 'var(--green)' },
    { label: 'Avg MTTR (proxy)', value: totals.avg_mttr_seconds != null ? `${totals.avg_mttr_seconds}s` : 'n/a', sub: 'Failure → next pass', color: 'var(--purple)' },
    { label: 'Contract violations', value: totals.contract_violations ?? 0, sub: 'Schema/contract failures', color: (totals.contract_violations ?? 0) ? 'var(--red)' : 'var(--green)' },
  ]

  return (
    <div>
      <PageHeader
        title="Dashboard"
        sub="Operational view across flow runs, contract checks, and change impact."
        actions={<button className="btn" onClick={run} disabled={loading}>{loading ? 'Refreshing...' : 'Refresh'}</button>}
      />
      <Alert type="error">{error}</Alert>
      <div className="grid-cards">
        {cards.map(c => (
          <div className="card" key={c.label}>
            <div className="card-label">{c.label}</div>
            <div className="card-value" style={{ color: c.color }}>{c.value}</div>
            <div className="card-sub">{c.sub}</div>
          </div>
        ))}
      </div>

      <div className="panel">
        <div className="panel-header">
          <div>
            <h2 className="panel-title">Flow health</h2>
            <p className="panel-sub">Per-flow execution health from captured run reports.</p>
          </div>
        </div>
        <div className="table-wrap">
          <table>
            <thead><tr><th>Flow</th><th>Runs</th><th>Pass</th><th>Fail</th><th>Pass rate</th><th>Stability</th><th>Avg duration</th><th>Contract violations</th><th>Last status</th></tr></thead>
            <tbody>
              {flows.length === 0 && <tr><td colSpan="9"><Empty>No flow runs yet. Run a flow to populate metrics.</Empty></td></tr>}
              {flows.map(f => (
                <tr key={f.flow_name}>
                  <td><strong>{f.flow_name}</strong></td>
                  <td>{f.runs}</td><td>{f.passed}</td><td>{f.failed}</td>
                  <td>{f.pass_rate}%</td>
                  <td>{f.is_flaky ? <Badge kind="amber">flaky</Badge> : <Badge kind="green">stable</Badge>}</td>
                  <td>{f.avg_duration_ms} ms</td>
                  <td>{f.contract_violations || 0}</td>
                  <td><StatusBadge status={f.last_status} /></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      <div className="panel">
        <div className="panel-header">
          <div>
            <h2 className="panel-title">Recent failures</h2>
            <p className="panel-sub">Triage these first. Use correlation ID for logs/traces and the AI Triage page for diagnosis.</p>
          </div>
        </div>
        <div className="table-wrap">
          <table>
            <thead><tr><th>Time</th><th>Flow</th><th>Failed step</th><th>Correlation ID</th><th>Report</th></tr></thead>
            <tbody>
              {failures.length === 0 && <tr><td colSpan="5"><Empty>No failures.</Empty></td></tr>}
              {failures.map((f, i) => (
                <tr key={i}>
                  <td className="small">{fmtTime(f.started_at)}</td>
                  <td><strong>{f.flow_name}</strong></td>
                  <td><code>{f.failed_step || '-'}</code></td>
                  <td className="mono small">{short(f.correlation_id, 36)}</td>
                  <td className="small">{f.report}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      <div className="panel">
        <div className="panel-header">
          <div>
            <h2 className="panel-title">Change impact (service → flows)</h2>
            <p className="panel-sub">Use this to pick the smallest safe test set for a PR.</p>
          </div>
        </div>
        <div className="table-wrap">
          <table>
            <thead><tr><th>Service</th><th>Flows</th></tr></thead>
            <tbody>
              {Object.keys(impact.services || {}).length === 0 && <tr><td colSpan="2"><Empty>No flow-to-service mappings found.</Empty></td></tr>}
              {Object.entries(impact.services || {}).map(([svc, fs]) => (
                <tr key={svc}><td><strong>{svc}</strong></td><td>{(fs || []).join(', ') || '-'}</td></tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  )
}

/* ---------------- Auth ---------------- */
function AuthPage() {
  const [config, setConfig] = useState('')
  const [configPath, setConfigPath] = useState('config/auth.yaml')
  const [profiles, setProfiles] = useState([])
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [testing, setTesting] = useState(false)
  const [msg, setMsg] = useState(null)
  const [err, setErr] = useState(null)
  const [env, setEnv] = useState('default')
  const [testProfile, setTestProfile] = useState('')
  const [testResult, setTestResult] = useState(null)
  const [secretCheck, setSecretCheck] = useState(null)
  const [checkingSecrets, setCheckingSecrets] = useState(false)

  const load = async () => {
    setLoading(true); setErr(null)
    try {
      const c = await api.get('/api/config/auth')
      setConfig(c.content)
      setConfigPath(c.path)
      const p = await api.get(`/api/auth/profiles?config_path=${encodeURIComponent('config/auth.yaml')}&env=${encodeURIComponent(env)}`)
      setProfiles(p.profiles || [])
      if (!testProfile && (p.profiles || []).length) setTestProfile(p.profiles[0].profile)
    } catch (e) { setErr(e.message) }
    finally { setLoading(false) }
  }

  useEffect(() => { load() }, []) // eslint-disable-line

  const save = async () => {
    setSaving(true); setMsg(null); setErr(null)
    try {
      await api.put('/api/config/auth', { path: configPath, content: config })
      setMsg('Auth config saved.')
      await load()
    } catch (e) { setErr(e.message) }
    finally { setSaving(false) }
  }

  const refreshProfiles = async () => {
    setErr(null)
    try {
      const p = await api.get(`/api/auth/profiles?config_path=${encodeURIComponent('config/auth.yaml')}&env=${encodeURIComponent(env)}`)
      setProfiles(p.profiles || [])
    } catch (e) { setErr(e.message) }
  }

  const runTest = async () => {
    if (!testProfile) return
    setTesting(true); setTestResult(null); setErr(null)
    try {
      const r = await api.post('/api/auth/test', { profile: testProfile, env, config_path: 'config/auth.yaml' })
      setTestResult(r)
    } catch (e) { setErr(e.message) }
    finally { setTesting(false) }
  }

  const runSecretCheck = async () => {
    setCheckingSecrets(true); setSecretCheck(null); setErr(null)
    try {
      const r = await api.get(`/api/auth/secrets/check?config_path=${encodeURIComponent('config/auth.yaml')}&env=${encodeURIComponent(env)}`)
      setSecretCheck(r)
    } catch (e) { setErr(e.message) }
    finally { setCheckingSecrets(false) }
  }

  return (
    <div>
      <PageHeader
        title="Auth Profiles"
        sub="Manage auth configs for all services (OAuth2, API key, JWT, session, custom token exchange). Secrets must stay in env/vault references."
        actions={<><button className="btn" onClick={load} disabled={loading}>Reload</button><button className="btn btn-primary" onClick={save} disabled={saving}>{saving ? 'Saving...' : 'Save config'}</button></>}
      />
      <Alert type="error">{err}</Alert>
      <Alert type="success">{msg}</Alert>

      <div className="split">
        <div>
          <div className="panel">
            <div className="panel-header">
              <div><h2 className="panel-title">Profiles</h2><p className="panel-sub">Resolved from config for the selected env.</p></div>
            </div>
            <div className="panel-body">
              <div className="form-group mb-16">
                <label>Environment</label>
                <div className="flex">
                  <input type="text" value={env} onChange={e => setEnv(e.target.value)} placeholder="default / staging / prod" />
                  <button className="btn btn-small" onClick={refreshProfiles}>Apply</button>
                </div>
              </div>
              <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                {profiles.length === 0 && <div className="small">No profiles found.</div>}
                {profiles.map(p => (
                  <div key={p.profile} className={`list-item ${testProfile === p.profile ? 'active' : ''}`} style={{ border: '1px solid #edf0f3', borderRadius: 8 }} onClick={() => setTestProfile(p.profile)}>
                    <div className="list-item-title">{p.profile}</div>
                    <div className="list-item-sub">{p.type}</div>
                    <div className="list-item-meta">
                      <Badge kind="blue">{p.type}</Badge>
                      <Badge kind="gray">{p.env}</Badge>
                    </div>
                  </div>
                ))}
              </div>
            </div>
          </div>

          <div className="panel">
            <div className="panel-header">
              <div><h2 className="panel-title">Test auth</h2><p className="panel-sub">Acquire token/credentials for a profile (safe summary only).</p></div>
            </div>
            <div className="panel-body">
              <div className="form-group mb-16">
                <label>Profile</label>
                <select value={testProfile} onChange={e => setTestProfile(e.target.value)}>
                  <option value="">Select profile</option>
                  {profiles.map(p => <option key={p.profile} value={p.profile}>{p.profile}</option>)}
                </select>
              </div>
              <button className="btn btn-primary" onClick={runTest} disabled={testing || !testProfile}>{testing ? 'Testing...' : 'Test profile'}</button>
              {testResult && (
                <div className="mt-16">
                  <Alert type={testResult.ok ? 'success' : 'error'}>{testResult.ok ? 'Auth acquired successfully.' : (testResult.error || 'Auth failed')}</Alert>
                  <JsonBlock value={testResult} maxHeight={260} />
                </div>
              )}
            </div>
          </div>

          <div className="panel">
            <div className="panel-header">
              <div>
                <h2 className="panel-title">Environment &amp; secrets presence</h2>
                <p className="panel-sub">Checks that required secret references are present for the selected env. Shows reference names only — never secret values.</p>
              </div>
            </div>
            <div className="panel-body">
              <div className="flex mb-16">
                <button className="btn btn-primary" onClick={runSecretCheck} disabled={checkingSecrets}>{checkingSecrets ? 'Checking...' : 'Check secrets presence'}</button>
                {secretCheck && <span className="small">Env: <strong>{secretCheck.env}</strong> · {secretCheck.total_profiles} profile(s) · {secretCheck.profiles_with_missing || 0} with missing</span>}
              </div>
              {secretCheck && (
                <>
                  <Alert type={secretCheck.total_missing === 0 ? 'success' : 'warn'}>
                    {secretCheck.total_missing === 0
                      ? 'All secret references for this environment are present.'
                      : `${secretCheck.total_missing} secret reference(s) missing across ${secretCheck.profiles_with_missing} profile(s).`}
                  </Alert>
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
                    {(secretCheck.profiles || []).map(p => (
                      <div key={p.profile} style={{ border: '1px solid #edf0f3', borderRadius: 8, padding: 10, background: p.ok ? '#fbfefd' : '#fffaf8' }}>
                        <div className="flex" style={{ justifyContent: 'space-between', marginBottom: 6 }}>
                          <div className="flex" style={{ gap: 8 }}>
                            <strong>{p.profile}</strong>
                            <Badge kind="gray">{p.type || 'unknown'}</Badge>
                          </div>
                          <Badge kind={p.ok ? 'green' : 'red'}>{p.ok ? 'ready' : `${p.missing_count} missing`}</Badge>
                        </div>
                        {p.error && <div className="small" style={{ color: 'var(--red)' }}>{p.error}</div>}
                        {(p.refs || []).length === 0 && !p.error && <div className="small muted">No secret references (uses plain/literal values only).</div>}
                        {(p.refs || []).length > 0 && (
                          <table style={{ marginTop: 6 }}>
                            <thead><tr><th>Config key</th><th>Kind</th><th>Reference</th><th>Status</th></tr></thead>
                            <tbody>
                              {p.refs.map((r, i) => (
                                <tr key={i}>
                                  <td className="mono small">{r.config_path}</td>
                                  <td><Badge kind="blue">{r.kind}</Badge></td>
                                  <td className="mono small">{r.kind === 'env_template' ? r.ref : (r.name ? (r.kind === 'env' || r.kind === 'dotenv' ? `${r.kind}:${r.name}` : r.name) : (r.path ? `file:${r.path}` : r.ref))}</td>
                                  <td>{r.present ? <Badge kind="green">present</Badge> : <Badge kind="red">missing</Badge>} <span className="small muted">{r.present ? '' : r.detail}</span></td>
                                </tr>
                              ))}
                            </tbody>
                          </table>
                        )}
                      </div>
                    ))}
                  </div>
                </>
              )}
              {!secretCheck && <div className="small muted">Run a check to see which env vars / file / vault references are missing for each profile in <strong>{env}</strong>.</div>}
            </div>
          </div>
        </div>

        <div className="panel">
          <div className="panel-header">
            <div><h2 className="panel-title">config/auth.yaml</h2><p className="panel-sub">No secrets — use ${'{ENV_VAR}'} / env: / file: / vault:// references.</p></div>
          </div>
          <div className="panel-body">
            <textarea className="tall" value={config} onChange={e => setConfig(e.target.value)} spellCheck={false} />
          </div>
        </div>
      </div>
    </div>
  )
}

/* ---------------- Flows ---------------- */
function FlowsPage() {
  const [flows, setFlows] = useState([])
  const [selected, setSelected] = useState(null)
  const [content, setContent] = useState('')
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [running, setRunning] = useState(false)
  const [validating, setValidating] = useState(false)
  const [msg, setMsg] = useState(null)
  const [err, setErr] = useState(null)
  const [runResult, setRunResult] = useState(null)
  const [validation, setValidation] = useState(null)
  const [env, setEnv] = useState('local')
  const [varsText, setVarsText] = useState('{\n  \n}')
  const [autoContracts, setAutoContracts] = useState(true)

  const load = async () => {
    setLoading(true); setErr(null)
    try {
      const r = await api.get('/api/flows')
      setFlows(r.flows || [])
      if (!selected && (r.flows || []).length) {
        await selectFlow(r.flows[0].path)
      } else if (selected) {
        await selectFlow(selected, false)
      }
    } catch (e) { setErr(e.message) }
    finally { setLoading(false) }
  }

  const selectFlow = async (path, clearMsg = true) => {
    if (clearMsg) { setMsg(null); setErr(null); setRunResult(null); setValidation(null) }
    setSelected(path)
    try {
      const r = await api.get(`/api/flows/content?path=${encodeURIComponent(path)}`)
      setContent(r.content)
    } catch (e) { setErr(e.message) }
  }

  useEffect(() => { load() }, []) // eslint-disable-line

  const save = async () => {
    if (!selected) return
    setSaving(true); setMsg(null); setErr(null)
    try {
      await api.put('/api/flows/content', { path: selected, content })
      setMsg('Flow saved.')
      await load()
    } catch (e) { setErr(e.message) }
    finally { setSaving(false) }
  }

  const validate = async () => {
    if (!selected) return
    setValidating(true); setValidation(null); setErr(null)
    try {
      // save first? no, validate file on disk
      const r = await api.post('/api/flows/validate', { flow_path: selected, settings_path: 'config/settings.yaml', env })
      setValidation(r)
    } catch (e) { setErr(e.message) }
    finally { setValidating(false) }
  }

  const run = async () => {
    if (!selected) return
    setRunning(true); setRunResult(null); setErr(null); setMsg(null)
    try {
      let variables = {}
      if (varsText.trim()) {
        try { variables = JSON.parse(varsText) } catch (e) { throw new Error('Variables must be valid JSON object') }
      }
      const r = await api.post('/api/flows/run', {
        flow_path: selected,
        env: env || undefined,
        variables,
        auth_config: 'config/auth.yaml',
        settings_path: 'config/settings.yaml',
        contracts_root: autoContracts ? 'contracts' : null,
        auto_validate_contracts: autoContracts,
      })
      setRunResult(r)
      if (r.ok) setMsg(`Flow run ${r.result?.status || 'completed'}.`)
    } catch (e) { setErr(e.message) }
    finally { setRunning(false) }
  }

  const newFlow = () => {
    const name = prompt('New flow file name (e.g. my_flow.yaml):')
    if (!name) return
    const path = name.startsWith('flows/') ? name : `flows/${name.endsWith('.yaml') || name.endsWith('.yml') ? name : name + '.yaml'}`
    const template = `name: ${name.replace(/^flows\//,'').replace(/\.ya?ml$/,'')}\ndescription: New flow\nversion: 1\nenv: local\nvariables: {}\nsteps:\n  - name: step_1\n    request:\n      service: orders\n      method: GET\n      path: /api/example\n      auth_profile: orders_api\n    assert:\n      status: 200\n`
    setSelected(path)
    setContent(template)
    setMsg(`New flow draft loaded (${path}). Click Save to create it.`)
  }

  return (
    <div>
      <PageHeader
        title="Flows"
        sub="Create and run multi-component API flows (extract variables, assert, poll, cleanup) across services."
        actions={<><button className="btn" onClick={newFlow}>New flow</button><button className="btn" onClick={load} disabled={loading}>Reload</button><button className="btn" onClick={save} disabled={saving || !selected}>{saving ? 'Saving...' : 'Save'}</button></>}
      />
      <Alert type="error">{err}</Alert>
      <Alert type="success">{msg}</Alert>

      <div className="split">
        <div className="list-pane">
          <div className="panel-header"><h2 className="panel-title">Flow files</h2></div>
          {flows.length === 0 && <Empty>No flows found in <code>flows/</code>.</Empty>}
          {flows.map(f => (
            <div key={f.path} className={`list-item ${selected === f.path ? 'active' : ''}`} onClick={() => selectFlow(f.path)}>
              <div className="list-item-title">{f.flow_name || f.name}</div>
              <div className="list-item-sub">{f.path}</div>
              <div className="list-item-meta">
                <Badge kind="gray">{f.steps_count || 0} steps</Badge>
                {f.env && <Badge kind="blue">{f.env}</Badge>}
              </div>
            </div>
          ))}
        </div>

        <div>
          <div className="panel">
            <div className="panel-header">
              <div>
                <h2 className="panel-title">{selected || 'Select a flow'}</h2>
                <p className="panel-sub">YAML flow definition. Use {'{{variable}}'} for templating and service+path for env resolution.</p>
              </div>
            </div>
            <div className="panel-body">
              <textarea className="tall" value={content} onChange={e => setContent(e.target.value)} spellCheck={false} placeholder="Select or create a flow..." />
            </div>
          </div>

          <div className="panel">
            <div className="panel-header">
              <div><h2 className="panel-title">Validate / Run</h2><p className="panel-sub">Runs use config/auth.yaml + config/settings.yaml and can auto-validate responses against contracts.</p></div>
            </div>
            <div className="panel-body">
              <div className="toolbar">
                <div className="form-group">
                  <label>Environment</label>
                  <input type="text" value={env} onChange={e => setEnv(e.target.value)} placeholder="local / staging" />
                </div>
                <div className="form-group" style={{ minWidth: 220 }}>
                  <label>Options</label>
                  <label style={{ fontWeight: 400, display: 'flex', gap: 8, alignItems: 'center' }}>
                    <input type="checkbox" checked={autoContracts} onChange={e => setAutoContracts(e.target.checked)} />
                    Auto-validate contracts
                  </label>
                </div>
                <div className="spacer" />
                <button className="btn" onClick={validate} disabled={validating || !selected}>{validating ? 'Validating...' : 'Validate'}</button>
                <button className="btn btn-primary" onClick={run} disabled={running || !selected}>{running ? 'Running...' : 'Run flow'}</button>
              </div>
              <div className="form-group">
                <label>Variables (JSON)</label>
                <textarea className="medium" value={varsText} onChange={e => setVarsText(e.target.value)} spellCheck={false} style={{ minHeight: 100 }} />
                <div className="help">Optional runtime overrides, e.g. {'{"customer_id":"CUST-100"}'}</div>
              </div>

              {validation && (
                <div className="mt-16">
                  <Alert type={validation.valid ? 'success' : 'error'}>
                    {validation.valid ? `Flow is valid (${validation.steps} steps, ${validation.cleanup_steps} cleanup).` : `Flow has ${validation.errors.length} error(s).`}
                  </Alert>
                  {(validation.errors || []).length > 0 && <JsonBlock value={{ errors: validation.errors, warnings: validation.warnings }} maxHeight={180} />}
                  {(validation.warnings || []).length > 0 && validation.valid && <JsonBlock value={{ warnings: validation.warnings }} maxHeight={120} />}
                </div>
              )}

              {runResult && (
                <div className="mt-16">
                  <Alert type={runResult.ok && runResult.result?.status === 'passed' ? 'success' : 'error'}>
                    {runResult.ok ? `Run ${runResult.result?.status}. Duration: ${Math.round(runResult.result?.duration_ms || 0)} ms. Report: ${runResult.result?.report_path || '-'}` : (runResult.error || 'Run failed')}
                  </Alert>
                  {runResult.result && (
                    <>
                      <div className="stat-row">
                        <div className="stat-pill"><strong>Status</strong> {runResult.result.status}</div>
                        <div className="stat-pill"><strong>Env</strong> {runResult.result.env}</div>
                        <div className="stat-pill"><strong>Duration</strong> {Math.round(runResult.result.duration_ms || 0)} ms</div>
                        <div className="stat-pill"><strong>Correlation</strong> <span className="mono">{short(runResult.result.correlation_id, 20)}</span></div>
                      </div>
                      <div className="table-wrap mb-16">
                        <table>
                          <thead><tr><th>Step</th><th>Phase</th><th>Status</th><th>HTTP</th><th>Assertions</th><th>Duration</th><th>Error</th></tr></thead>
                          <tbody>
                            {(runResult.result.steps || []).map((s, i) => (
                              <tr key={i}>
                                <td><strong>{s.name}</strong></td>
                                <td>{s.phase}</td>
                                <td><StatusBadge status={s.status} /></td>
                                <td>{s.response_status ?? '-'}</td>
                                <td>{(s.assertions || []).length ? `${(s.assertions||[]).filter(a=>a.passed).length}/${(s.assertions||[]).length} passed` : '-'}</td>
                                <td>{Math.round(s.duration_ms || 0)} ms</td>
                                <td className="small" style={{ color: s.error ? 'var(--red)' : 'inherit' }}>{short(s.error, 120)}</td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                      <details>
                        <summary className="small" style={{ cursor: 'pointer', marginBottom: 8 }}>Full run result (JSON)</summary>
                        <JsonBlock value={runResult.result} maxHeight={420} />
                      </details>
                    </>
                  )}
                  {!runResult.ok && runResult.traceback && <pre className="code-block" style={{ maxHeight: 200 }}>{runResult.traceback}</pre>}
                </div>
              )}
            </div>
          </div>
        </div>
      </div>
    </div>
  )
}

/* ---------------- Bruno ---------------- */
function BrunoPage() {
  const [collectionPath, setCollectionPath] = useState('examples/bruno-hub-api')
  const [collection, setCollection] = useState(null)
  const [loading, setLoading] = useState(false)
  const [running, setRunning] = useState(false)
  const [previewing, setPreviewing] = useState(false)
  const [err, setErr] = useState(null)
  const [msg, setMsg] = useState(null)
  const [envName, setEnvName] = useState('')
  const [extraVars, setExtraVars] = useState('{\n  \n}')
  const [selected, setSelected] = useState({}) // rel_path -> bool
  const [selectAll, setSelectAll] = useState(true)
  const [stopOnFail, setStopOnFail] = useState(false)
  const [executeJs, setExecuteJs] = useState(false)
  const [jsSandbox, setJsSandbox] = useState(null)
  useEffect(() => {
    api.get('/api/bruno/js-sandbox').then(setJsSandbox).catch(() => setJsSandbox({ available: false, reason: 'status unavailable' }))
  }, [])
  const [timeoutSeconds, setTimeoutSeconds] = useState(30)
  const [runResult, setRunResult] = useState(null)
  const resultsRef = useRef(null)
  const [expanded, setExpanded] = useState({})
  const [expandedReq, setExpandedReq] = useState({})
  const [reqDetailTab, setReqDetailTab] = useState({}) // per request key
  const [resDetailTab, setResDetailTab] = useState({}) // per result key
  const [reqScriptTab, setReqScriptTab] = useState({}) // per request key: pre|post|tests
  const [draftRequests, setDraftRequests] = useState([])
  const [draftEnvs, setDraftEnvs] = useState([])
  const [draftName, setDraftName] = useState('')
  const [saveBusy, setSaveBusy] = useState(false)
  const [editingReq, setEditingReq] = useState({}) // key -> bool
  // Auth Broker mapping (optional)
  const [authProfiles, setAuthProfiles] = useState([])
  const [authProfileDefault, setAuthProfileDefault] = useState('') // '' = use Bruno auth
  const [authProfileEnv, setAuthProfileEnv] = useState('default')
  const [requestAuthProfiles, setRequestAuthProfiles] = useState({}) // key -> profile
  // Run history
  const [brunoReports, setBrunoReports] = useState([])
  const [recentCollections, setRecentCollections] = useState([])
  const [reportsLoading, setReportsLoading] = useState(false)
  // Mapping presets
  const [mappingPresets, setMappingPresets] = useState([])
  const [presetName, setPresetName] = useState('')
  const [selectedPreset, setSelectedPreset] = useState('')
  const [presetBusy, setPresetBusy] = useState(false)
  // UI filters
  const [filterText, setFilterText] = useState('')
  const [folderFilter, setFolderFilter] = useState('')
  // Environment variable overrides (per env name) for secrets/missing values
  const [envOverrides, setEnvOverrides] = useState({}) // { [envName]: { [varName]: value } }
  const [envEditorOpen, setEnvEditorOpen] = useState({}) // { [envName]: bool }
  const [brunoPanelTab, setBrunoPanelTab] = useState('requests') // 'requests' | 'environments'

  const loadBrunoReports = async () => {
    setReportsLoading(true)
    try {
      const r = await api.get('/api/bruno/reports?limit=20')
      setBrunoReports(r.reports || [])
    } catch (e) { /* ignore */ }
    finally { setReportsLoading(false) }
  }

  const loadMappingPresets = async () => {
    try {
      const r = await api.get('/api/bruno/mapping-presets')
      setMappingPresets(r.presets || [])
    } catch (e) { /* ignore */ }
  }

  useEffect(() => {
    (async () => {
      try {
        const r = await api.get('/api/auth/profiles?config_path=config/auth.yaml&env=default')
        setAuthProfiles(r.profiles || [])
      } catch (e) { /* ignore */ }
    })()
    loadBrunoReports()
    loadRecentCollections()
    loadMappingPresets()
  }, [])

  const loadRecentCollections = async () => {
    try {
      const r = await api.get('/api/bruno/recent')
      setRecentCollections(r.collections || [])
    } catch (e) { /* the list is optional */ }
  }

  const removeRecentCollection = async (path) => {
    try {
      await api.post('/api/bruno/recent/remove', { path })
      loadRecentCollections()
    } catch (e) { setErr(e.message) }
  }

  // Re-run a previously loaded collection: load it (to get its environments), then run it.
  // Uses the saved environment (or the first one). Values typed into the environment editor are not kept.
  const runRecentCollection = async (entry) => {
    setRunning(true); setErr(null); setMsg(null); setRunResult(null); setExpanded({})
    try {
      const lr = await api.post('/api/bruno/load', { path: entry.path })
      const envs = lr.collection?.environments || []
      const env = (entry.last_env && envs.some(e => e.name === entry.last_env)) ? entry.last_env : (envs[0]?.name || undefined)
      const r = await api.post('/api/bruno/run', {
        path: entry.path,
        environment: env,
        execute_js: executeJs || undefined,
        timeout_seconds: Number(timeoutSeconds) || 30,
        stop_on_fail: stopOnFail,
        auth_profile_env: authProfileEnv || 'default',
        auth_broker_config: 'config/auth.yaml',
      })
      setRunResult(r)
      if (r.ok) {
        setMsg(`Re-ran \"${entry.name}\": ${r.counts?.passed || 0} passed, ${r.counts?.failed || 0} failed, ${r.counts?.error || 0} error(s).`)
        loadBrunoReports()
      } else {
        setErr(r.error || 'Run failed')
      }
      setTimeout(() => resultsRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' }), 50)
    } catch (e) {
      setErr(e.message)
    } finally {
      setRunning(false)
      loadRecentCollections()
    }
  }

  const loadCollection = async (override) => {
    const target = (typeof override === 'string' ? override : collectionPath).trim()
    if (!target) { setErr('Enter a Bruno collection path (folder, .bru/.yml, or .zip).'); return }
    if (typeof override === 'string') setCollectionPath(target)
    setLoading(true); setErr(null); setMsg(null); setRunResult(null)
    try {
      const r = await api.post('/api/bruno/load', { path: target })
      loadRecentCollections()
      setCollection(r.collection)
      const reqs = r.collection?.requests || []
      // editable draft copy (used for edits + save-as)
      setDraftRequests(JSON.parse(JSON.stringify(reqs)))
      setDraftEnvs(JSON.parse(JSON.stringify(r.collection?.environments || [])))
      setDraftName(((r.collection?.name || 'collection') + '-copy').slice(0, 60))
      setEditingReq({})
      const sel = {}
      reqs.forEach(req => { sel[req.rel_path || req.name] = true })
      setSelected(sel)
      setSelectAll(true)
      setFolderFilter('')
      setFilterText('')
      // default env
      const envs = r.collection?.environments || []
      const nextEnvName = (envs.length && !envName) ? envs[0].name : (envName || (envs[0]?.name || ''))
      if (nextEnvName && !envName) setEnvName(nextEnvName)
      // init per-env override tables (keep empty values; user fills secrets/missing)
      const nextOverrides = {}
      const nextOpen = {}
      envs.forEach((e, idx) => {
        const name = e.name || `env-${idx + 1}`
        nextOverrides[name] = {}
        // open all env tables by default so secrets/missing vars are visible before run
        nextOpen[name] = true
      })
      setEnvOverrides(nextOverrides)
      setEnvEditorOpen(nextOpen)
      setMsg(`Loaded collection "${r.collection?.name}" (${reqs.length} request(s), ${envs.length} env(s)).`)
    } catch (e) {
      setCollection(null)
      setErr(e.message)
    } finally { setLoading(false) }
  }

  const toggleOne = (key) => {
    setSelected(prev => {
      const next = { ...prev, [key]: !prev[key] }
      const reqs = collection?.requests || []
      setSelectAll(reqs.length > 0 && reqs.every(r => next[r.rel_path || r.name]))
      return next
    })
  }

  const toggleAll = () => {
    const reqs = collection?.requests || []
    const nextVal = !selectAll
    const next = {}
    reqs.forEach(r => { next[r.rel_path || r.name] = nextVal })
    setSelected(next)
    setSelectAll(nextVal)
  }

  const saveMappingPreset = async () => {
    const name = presetName.trim()
    if (!name) { setErr('Enter a preset name to save.'); return }
    setPresetBusy(true); setErr(null); setMsg(null)
    try {
      const payload = {
        name,
        collection_path: collectionPath.trim() || undefined,
        environment: envName || undefined,
        auth_profile: authProfileDefault || undefined,
        auth_profile_env: authProfileEnv || 'default',
        request_auth_profiles: Object.fromEntries(Object.entries(requestAuthProfiles).filter(([_, v]) => !!v)),
      }
      const r = await api.post('/api/bruno/mapping-presets', payload)
      setMsg(`Saved mapping preset "${r.preset?.name || name}".`)
      setSelectedPreset(r.preset?.name || name)
      await loadMappingPresets()
    } catch (e) { setErr(e.message) }
    finally { setPresetBusy(false) }
  }

  const applyMappingPreset = async (name) => {
    setSelectedPreset(name)
    if (!name) return
    setPresetBusy(true); setErr(null); setMsg(null)
    try {
      const r = await api.get(`/api/bruno/mapping-preset?name=${encodeURIComponent(name)}`)
      const p = r.preset || {}
      if (p.collection_path && !collectionPath.trim()) setCollectionPath(p.collection_path)
      if (p.environment) setEnvName(p.environment)
      setAuthProfileDefault(p.auth_profile || '')
      setAuthProfileEnv(p.auth_profile_env || 'default')
      setRequestAuthProfiles(p.request_auth_profiles || {})
      setPresetName(p.name || name)
      setMsg(`Loaded mapping preset "${p.name || name}". ${p.collection_path ? 'Collection/env/mapping applied.' : 'Mapping applied.'}`)
    } catch (e) { setErr(e.message) }
    finally { setPresetBusy(false) }
  }

  const deleteMappingPreset = async () => {
    const name = selectedPreset || presetName.trim()
    if (!name) { setErr('Select a preset to delete.'); return }
    setPresetBusy(true); setErr(null); setMsg(null)
    try {
      await api.delete(`/api/bruno/mapping-presets?name=${encodeURIComponent(name)}`)
      setMsg(`Deleted mapping preset "${name}".`)
      if (selectedPreset === name) setSelectedPreset('')
      await loadMappingPresets()
    } catch (e) { setErr(e.message) }
    finally { setPresetBusy(false) }
  }

  const updateDraftRequest = (key, patch) => {
    setDraftRequests(prev => (prev || []).map(r => ((r.rel_path || r.name) === key ? { ...r, ...patch } : r)))
  }

  const saveCollectionCopy = async (loadAfter = false) => {
    if (!collection) { setErr('Load a collection first.'); return }
    const name = (draftName || '').trim()
    if (!name) { setErr('Enter a name for the new collection copy.'); return }
    setSaveBusy(true); setErr(null); setMsg(null)
    try {
      // merge env table overrides into envs for saving (non-empty overrides win)
      const mergedEnvs = (draftEnvs || []).map(e => {
        const ename = e.name
        const o = (envOverrides && envOverrides[ename]) ? envOverrides[ename] : {}
        const vars = { ...(e.variables || {}) }
        for (const [k, v] of Object.entries(o)) {
          if (v !== undefined && v !== null && String(v).trim() !== '') vars[k] = v
        }
        return { ...e, variables: vars }
      })
      const payload = {
        source_path: collectionPath.trim(),
        new_name: name,
        save_dir: 'collections',
        collection: {
          name,
          collection_meta: collection.collection_meta || {},
          environments: mergedEnvs,
          requests: draftRequests || [],
        }
      }
      const r = await api.post('/api/bruno/save', payload)
      setMsg(`Saved collection copy to ${r.saved_path} (${r.requests_count} requests).`)
      setCollectionPath(r.saved_path)
      if (loadAfter) {
        // load the saved copy
        const lr = await api.post('/api/bruno/load', { path: r.saved_path })
        setCollection(lr.collection)
        const reqs2 = lr.collection?.requests || []
        setDraftRequests(JSON.parse(JSON.stringify(reqs2)))
        setDraftEnvs(JSON.parse(JSON.stringify(lr.collection?.environments || [])))
        setDraftName(((lr.collection?.name || 'collection') + '-copy').slice(0, 60))
        setEditingReq({})
        const sel = {}
        reqs2.forEach(req => { sel[req.rel_path || req.name] = true })
        setSelected(sel); setSelectAll(true)
        setMsg(`Saved and loaded: ${r.saved_path}`)
      }
      return r
    } catch (e) {
      setErr(e.message)
    } finally {
      setSaveBusy(false)
    }
  }

  const run = async (selectedKeysOverride = null, opts = {}) => {
    if (!collectionPath.trim()) { setErr('Load a collection first.'); return }
    const dryRun = !!opts.dryRun
    if (dryRun) setPreviewing(true); else setRunning(true)
    setErr(null); setMsg(null); setRunResult(null); setExpanded({})
    try {
      let vars = {}
      if (extraVars.trim()) {
        try { vars = JSON.parse(extraVars) } catch (e) { throw new Error('Extra variables must be valid JSON object') }
      }
      // Merge per-environment table overrides (secrets/missing values) for the selected env.
      // Only non-empty values are sent; extraVars JSON (below) takes precedence over table values.
      const tableOverrides = {}
      const selectedEnvName = envName || ''
      if (selectedEnvName && envOverrides[selectedEnvName]) {
        for (const [k, v] of Object.entries(envOverrides[selectedEnvName])) {
          if (v !== undefined && v !== null && String(v).trim() !== '') {
            tableOverrides[k] = v
          }
        }
      }
      const mergedVars = { ...tableOverrides, ...vars }
      const reqs = collection?.requests || []
      const selectedKeys = Array.isArray(selectedKeysOverride)
        ? selectedKeysOverride
        : reqs.filter(r => selected[r.rel_path || r.name]).map(r => r.rel_path || r.name)
      const payload = {
        path: collectionPath.trim(),
        environment: envName || undefined,
        environment_vars: mergedVars,
        selected: (selectedKeys && selectedKeys.length > 0 && (Array.isArray(selectedKeysOverride) || selectedKeys.length < reqs.length)) ? selectedKeys : undefined,
        folder: folderFilter || undefined,
        stop_on_fail: stopOnFail,
        timeout_seconds: Number(timeoutSeconds) || 30,
        dry_run: dryRun || undefined,
        execute_js: (executeJs && !dryRun) || undefined,
        auth_profile: authProfileDefault || undefined,
        auth_profile_env: authProfileEnv || 'default',
        auth_broker_config: 'config/auth.yaml',
        request_auth_profiles: Object.fromEntries(Object.entries(requestAuthProfiles).filter(([_, v]) => !!v)),
      }
      const r = await api.post(dryRun ? '/api/bruno/preview' : '/api/bruno/run', payload)
      setRunResult(r)
      if (r.ok) {
        if (dryRun) {
          setMsg(`Dry-run preview ready: ${r.counts?.dry_run || 0} request(s) resolved (no HTTP sent).`)
        } else {
          setMsg(`Run completed: ${r.counts?.passed || 0} passed, ${r.counts?.failed || 0} failed, ${r.counts?.error || 0} error(s).`)
          loadBrunoReports()
        }
      } else {
        setErr(r.error || (dryRun ? 'Preview failed' : 'Run failed'))
      }
    } catch (e) {
      setErr(e.message)
    } finally {
      if (dryRun) setPreviewing(false); else setRunning(false)
    }
  }

  const runSingle = async (reqKey) => {
    if (!reqKey) return
    await run([reqKey])
  }

  const previewSingle = async (reqKey) => {
    if (!reqKey) return
    await run([reqKey], { dryRun: true })
  }

  const selectFailedOnly = () => {
    const results = runResult?.results || []
    if (!results.length) { setMsg('No previous run results to select from.'); return }
    const failed = new Set(results.filter(r => r.status === 'failed' || r.status === 'error').map(r => r.rel_path || r.name))
    const reqs = collection?.requests || []
    const next = {}
    reqs.forEach(r => { const k = r.rel_path || r.name; next[k] = failed.has(k) })
    setSelected(next)
    setSelectAll(false)
    setMsg(`Selected ${failed.size} failed/error request(s).`)
  }

  const rerunFailed = async () => {
    const results = runResult?.results || []
    const failedKeys = results.filter(r => r.status === 'failed' || r.status === 'error').map(r => r.rel_path || r.name).filter(Boolean)
    if (!failedKeys.length) { setMsg('No failed/error requests to rerun.'); return }
    await run(failedKeys)
  }

  const downloadRunJson = () => {
    if (!runResult) return
    const blob = new Blob([JSON.stringify(runResult, null, 2)], { type: 'application/json' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `bruno-${runResult.dry_run ? 'preview' : 'run'}-${Date.now()}.json`
    document.body.appendChild(a)
    a.click()
    a.remove()
    URL.revokeObjectURL(url)
  }

  const requests = collection ? draftRequests : []
  const availableFolders = Array.from(new Set(requests.map(r => {
    const rp = (r.rel_path || '').replace(/\\/g,'/')
    const idx = rp.indexOf('/')
    return idx > 0 ? rp.slice(0, idx) : ''
  }).filter(Boolean))).sort()
  const filteredRequests = requests.filter(r => {
    const q = filterText.trim().toLowerCase()
    const rp = (r.rel_path || '').replace(/\\/g,'/')
    if (folderFilter && !(rp === folderFilter || rp.startsWith(folderFilter + '/'))) return false
    if (!q) return true
    const hay = `${r.name || ''} ${r.method || ''} ${r.url || ''} ${r.rel_path || ''}`.toLowerCase()
    return hay.includes(q)
  })
  const envs = collection?.environments || []
  const counts = runResult?.counts
  const resultMap = {}
  ;(runResult?.results || []).forEach((r, i) => { resultMap[r.rel_path || r.name || String(i)] = r })

  const runResultsPanel = (
            <div className="panel" ref={resultsRef}>
              <div className="panel-header">
                <div>
                  <h2 className="panel-title">Run results</h2>
                  <p className="panel-sub">{runResult ? (runResult.dry_run ? `Preview completed in ${Math.round(runResult.duration_ms || 0)} ms (no HTTP sent)` : `Completed in ${Math.round(runResult.duration_ms || 0)} ms`) : 'Run or preview the collection to see results.'}</p>
                </div>
                {counts && (
                  <div className="flex">
                    <Badge kind="gray">total {counts.total}</Badge>
                    {runResult?.dry_run ? (
                      <Badge kind="blue">preview {counts.dry_run || 0}</Badge>
                    ) : (
                      <>
                        <Badge kind="green">pass {counts.passed}</Badge>
                        <Badge kind="red">fail {counts.failed}</Badge>
                      </>
                    )}
                    <Badge kind="amber">err {counts.error}</Badge>
                  </div>
                )}
              </div>
              <div className="panel-body">
                {!runResult && <Empty>No run yet.</Empty>}
                {runResult && !runResult.ok && <Alert type="error">{runResult.error || 'Run failed'}</Alert>}
                {runResult && runResult.ok && (
                  <>
                    <div className="stat-row">
                      {runResult?.dry_run ? (
                        <div className="stat-pill"><strong>Previewed</strong> {counts?.dry_run || 0}</div>
                      ) : (
                        <>
                          <div className="stat-pill"><strong>Passed</strong> {counts?.passed || 0}</div>
                          <div className="stat-pill"><strong>Failed</strong> {counts?.failed || 0}</div>
                        </>
                      )}
                      <div className="stat-pill"><strong>Errors</strong> {counts?.error || 0}</div>
                      <div className="stat-pill"><strong>Skipped</strong> {counts?.skipped || 0}</div>
                      <div className="stat-pill"><strong>Duration</strong> {Math.round(runResult.duration_ms || 0)} ms</div>
                    </div>
                    {runResult?.dry_run && <Alert type="info">Dry-run preview: requests were resolved (vars/auth/mapping/scripts-lite/body) but <strong>not sent</strong>. Post-response assertions/scripts are not evaluated.</Alert>}
                    <div className="small muted mb-16" style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
                      {runResult.report_path ? <span>Saved report: <code>{runResult.report_path}</code></span> : <span>{runResult.dry_run ? 'Dry-run preview (not saved to history).' : 'Report not saved.'}</span>}
                      <button className="btn btn-sm" onClick={downloadRunJson}>Download JSON</button>
                      {runResult.report_path && <a className="btn btn-sm" href={`/api/bruno/report/export?path=${encodeURIComponent(runResult.report_path)}&format=junit`} target="_blank" rel="noreferrer">Export JUnit</a>}
                      {runResult.report_path && <a className="btn btn-sm" href={`/api/bruno/report/export?path=${encodeURIComponent(runResult.report_path)}&format=html`} target="_blank" rel="noreferrer">Export HTML</a>}
                      {runResult.report_path && <a className="btn btn-sm" href={`/api/bruno/report/export?path=${encodeURIComponent(runResult.report_path)}&format=md`} target="_blank" rel="noreferrer">Export MD</a>}
                    </div>
                    <div className="table-wrap">
                      <table>
                        <thead><tr><th>Name</th><th>Method</th><th>Status</th><th>HTTP</th><th>Duration</th><th>Notes</th></tr></thead>
                        <tbody>
                          {(runResult.results || []).map((r, i) => {
                            const key = r.rel_path || r.name || String(i)
                            const isOpen = !!expanded[key]
                            return (
                              <React.Fragment key={i}>
                                <tr onClick={() => setExpanded(p => ({ ...p, [key]: !p[key] }))} style={{ cursor: 'pointer' }}>
                                  <td><strong>{r.name}</strong><div className="small muted">{r.rel_path || ''}</div></td>
                                  <td><Badge kind="blue">{r.method || '-'}</Badge></td>
                                  <td><StatusBadge status={r.status} /></td>
                                  <td>{r.http_status ?? '-'}</td>
                                  <td>{r.duration_ms != null ? `${Math.round(r.duration_ms)} ms` : '-'}</td>
                                  <td className="small">{r.error ? <span style={{color:'var(--red)'}}>{short(r.error, 120)}</span> : (r.notes && r.notes.length ? short(r.notes.join(' '), 100) : '-')}</td>
                                </tr>
                                {isOpen && (() => {
                                  const activeTab = resDetailTab[key] || 'response'
                                  const setTab = (t) => setResDetailTab(p => ({ ...p, [key]: t }))
                                  const resp = r.response || {}
                                  const reqSent = r.request || {}
                                  const hasAssertions = (r.assertions || []).length > 0
                                  const hasVars = r.extracted_vars && Object.keys(r.extracted_vars).length > 0
                                  return (
                                  <tr>
                                    <td colSpan="8" style={{ background: '#fafbfc' }}>
                                      <div style={{ padding: '10px 6px' }}>
                                        {r.error && <Alert type="error">{r.error}</Alert>}
                                        <div className="small mb-8" style={{ display: 'flex', gap: 12, flexWrap: 'wrap' }}>
                                          <span><strong>Auth source:</strong> {r.auth_source || 'bruno'}{r.auth_profile ? ` (profile: ${r.auth_profile})` : ''}</span>
                                          {r.http_status != null && <span><strong>Status:</strong> {r.http_status}{resp.status_text ? ` ${resp.status_text}` : ''}</span>}
                                          {r.duration_ms != null && <span><strong>Time:</strong> {Math.round(r.duration_ms)} ms</span>}
                                          {resp.size_bytes != null && <span><strong>Size:</strong> {resp.size_bytes} bytes</span>}
                                          {resp.content_type && <span><strong>Content-Type:</strong> {resp.content_type}</span>}
                                        </div>
                                        {(r.notes || []).length > 0 && <div className="small muted mb-8"><strong>Notes:</strong> {r.notes.join(' ')}</div>}

                                        <div className="tabs" style={{ marginBottom: 10, paddingLeft: 0, paddingRight: 0, background: 'transparent' }}>
                                          {[
                                            { id: 'response', label: 'Response Body' },
                                            { id: 'resHeaders', label: 'Response Headers' },
                                            { id: 'request', label: 'Request Sent' },
                                            { id: 'tests', label: `Assertions & Vars${(hasAssertions || hasVars) ? ' •' : ''}` },
                                          ].map(t => (
                                            <button key={t.id} type="button" className={`tab ${activeTab === t.id ? 'active' : ''}`} onClick={(e) => { e.stopPropagation(); setTab(t.id) }}>{t.label}</button>
                                          ))}
                                        </div>

                                        {activeTab === 'response' && (
                                          <div>
                                            {resp.body !== undefined && resp.body !== null ? (
                                              typeof resp.body === 'string' ? <pre style={{ margin: 0, maxHeight: 320, overflow: 'auto', fontSize: 12 }}>{resp.body}</pre> : <JsonBlock value={resp.body} maxHeight={320} />
                                            ) : <div className="small muted">{r.status === 'dry_run' ? 'No response (dry run — request was not sent).' : '(no response body)'}</div>}
                                          </div>
                                        )}

                                        {activeTab === 'resHeaders' && (
                                          <div>
                                            {resp.headers && Object.keys(resp.headers).length > 0 ? <JsonBlock value={resp.headers} maxHeight={280} /> : <div className="small muted">(no response headers)</div>}
                                          </div>
                                        )}

                                        {activeTab === 'request' && (
                                          <div>
                                            <div className="small muted mb-8">Redacted request as sent (resolved vars/auth/mapping).</div>
                                            <JsonBlock value={reqSent} maxHeight={320} />
                                          </div>
                                        )}

                                        {activeTab === 'tests' && (
                                          <div>
                                            <div className="small" style={{ fontWeight: 700, marginBottom: 6 }}>Assertions</div>
                                            {hasAssertions ? (
                                              <div className="table-wrap mb-16">
                                                <table>
                                                  <thead><tr><th>Expression</th><th>Operator</th><th>Actual</th><th>Result</th></tr></thead>
                                                  <tbody>
                                                    {(r.assertions || []).map((a, j) => (
                                                      <tr key={j}>
                                                        <td className="mono small">{a.expression}</td>
                                                        <td className="small">{a.operator}</td>
                                                        <td className="small mono">{typeof a.actual === 'object' ? JSON.stringify(a.actual) : String(a.actual ?? '')}</td>
                                                        <td>{a.passed ? <Badge kind="green">pass</Badge> : <Badge kind="red">fail</Badge>} {!a.passed && <span className="small" style={{color:'var(--red)'}}> {a.message}</span>}</td>
                                                      </tr>
                                                    ))}
                                                  </tbody>
                                                </table>
                                              </div>
                                            ) : <div className="small muted mb-16">No assertions evaluated.</div>}

                                            <div className="small" style={{ fontWeight: 700, marginBottom: 6 }}>Extracted vars (post-response / script-lite)</div>
                                            {hasVars ? <JsonBlock value={r.extracted_vars} maxHeight={160} /> : <div className="small muted mb-8">No vars extracted.</div>}

                                            {(r.notes || []).length > 0 && <div className="small muted mt-8"><strong>Notes:</strong> {r.notes.join(' ')}</div>}
                                          </div>
                                        )}
                                      </div>
                                    </td>
                                  </tr>
                                  )
                                })()}
                              </React.Fragment>
                            )
                          })}
                        </tbody>
                      </table>
                    </div>
                  </>
                )}
              </div>
            </div>
  )

  return (
    <div>
      <PageHeader
        title="Bruno Collections"
        sub="Import a Bruno collection (folder, .zip, .bru/.yml), pick an environment, and run all endpoints in one go. Supports folder/collection inheritance, env vars, script-lite chaining (no JS runtime), and Auth Broker mapping."
      />
      <Alert type="error">{err}</Alert>
      <Alert type="success">{msg}</Alert>

      <div className="panel">
        <div className="panel-header">
          <div>
            <h2 className="panel-title">Load collection</h2>
            <p className="panel-sub">Provide a path to a Bruno collection folder (bruno.json / opencollection.yml), a .bru/.yml request file, or a .zip export.</p>
          </div>
        </div>
        <div className="panel-body">
          <div className="form-grid">
            <div className="form-group" style={{ gridColumn: 'span 2' }}>
              <label>Collection folder path</label>
              <input type="text" value={collectionPath} onChange={e => setCollectionPath(e.target.value)} placeholder="C:\path\to\collection  or  /path/to/collection.zip" />
            </div>
            <div className="form-group">
              <label>&nbsp;</label>
              <button className="btn btn-primary" onClick={loadCollection} disabled={loading}>{loading ? 'Loading...' : 'Load collection'}</button>
            </div>
          </div>
          <div className="small muted mt-8">Optional JS sandbox: enable <em>Run scripts in JS sandbox</em> to execute pre-request, post-response and tests JavaScript (isolated: no network, no filesystem; disabled when isolation is unavailable). Default (off) uses script-lite. Script-lite (no JS runtime): declarative <code>assert</code> and <code>vars:post-response</code> are supported; common script patterns are best-effort parsed (<code>bru.setVar/getVar</code>, <code>req.setHeader</code>, simple <code>expect(...)</code> tests). Unsupported JS lines are reported, not executed. Collection/folder inheritance is applied. Auth comes from Bruno auth or an optional Auth Broker profile mapping.</div>
          <div style={{ marginTop: 16 }}>
            <div className="small" style={{ fontWeight: 700, marginBottom: 6 }}>Previously loaded collections</div>
            {recentCollections.length === 0 ? (
              <div className="small muted">None yet. Collections you load or run are listed here so you can re-run them.</div>
            ) : (
              <div className="table-wrap">
                <table>
                  <thead><tr><th>Collection</th><th>Path</th><th>Last used</th><th>Env</th><th></th></tr></thead>
                  <tbody>
                    {recentCollections.map((c) => (
                      <tr key={c.path}>
                        <td className="small" style={{ fontWeight: 600 }}>{c.name}</td>
                        <td className="small mono muted">{c.path}</td>
                        <td className="small muted">{c.last_used_at ? new Date(c.last_used_at).toLocaleString() : '-'}</td>
                        <td className="small">{c.last_env || '-'}</td>
                        <td style={{ whiteSpace: 'nowrap' }}>
                          {!c.exists && <span className="small" style={{ color: 'var(--red)', marginRight: 8 }}>folder missing</span>}
                          <button className="btn btn-sm" onClick={() => loadCollection(c.path)} disabled={loading || running || !c.exists}>Load</button>{' '}
                          <button className="btn btn-sm btn-primary" onClick={() => runRecentCollection(c)} disabled={loading || running || !c.exists}>Re-run</button>{' '}
                          <button className="btn btn-sm" onClick={() => removeRecentCollection(c.path)} disabled={running}>Remove</button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        </div>
      </div>

      {collection && (
        <div className="split split-equal">
          <div className="panel">
            <div className="panel-header">
              <div>
                <h2 className="panel-title">Collection: {collection.name}</h2>
                <p className="panel-sub">{collection.path}</p>
              </div>
              <div className="flex">
                <Badge kind="gray">{requests.length} request(s)</Badge>
                <Badge kind="gray">{envs.length} env(s)</Badge>
              </div>
            </div>
            <div className="panel-body">
              <div className="mb-16" style={{ padding: 12, border: '1px solid var(--line)', borderRadius: 10, background: '#fbfcfe' }}>
                <div className="flex" style={{ justifyContent: 'space-between', gap: 12, flexWrap: 'wrap', alignItems: 'end' }}>
                  <div style={{ flex: 1, minWidth: 220 }}>
                    <label className="small" style={{ display: 'block', marginBottom: 6, fontWeight: 600 }}>Save edited collection as (new copy)</label>
                    <input type="text" value={draftName} onChange={e => setDraftName(e.target.value)} placeholder="my-collection-copy" />
                    <div className="small muted mt-8">Saves a YAML copy under <code>collections/</code> in the workspace (edits + env overrides). Original is not modified.</div>
                  </div>
                  <div className="flex" style={{ gap: 8, flexWrap: 'wrap' }}>
                    <button className="btn btn-sm" onClick={() => saveCollectionCopy(false)} disabled={saveBusy || !collection}>{saveBusy ? 'Saving...' : 'Save copy'}</button>
                    <button className="btn btn-sm btn-primary" onClick={() => saveCollectionCopy(true)} disabled={saveBusy || !collection}>{saveBusy ? 'Saving...' : 'Save & Load copy'}</button>
                  </div>
                </div>
              </div>
              <div className="form-grid mb-16">
                <div className="form-group">
                  <label>Environment</label>
                  <select value={envName} onChange={e => setEnvName(e.target.value)}>
                    <option value="">(no environment)</option>
                    {envs.map((e, i) => <option key={i} value={e.name}>{e.name}</option>)}
                  </select>
                </div>
                <div className="form-group">
                  <label>Timeout (seconds)</label>
                  <input type="number" min="1" max="300" value={timeoutSeconds} onChange={e => setTimeoutSeconds(e.target.value)} />
                </div>
                <div className="form-group">
                  <label>Auth Broker profile override (optional)</label>
                  <select value={authProfileDefault} onChange={e => setAuthProfileDefault(e.target.value)}>
                    <option value="">Use Bruno auth (default)</option>
                    {authProfiles.map((p, i) => <option key={i} value={p.profile}>{p.profile} ({p.type})</option>)}
                  </select>
                  <div className="small muted mt-8">Maps all requests to a hub Auth Broker profile (for complex token-exchange cases). Per-request override below takes precedence.</div>
                </div>
                <div className="form-group">
                  <label>Auth profile env</label>
                  <input type="text" value={authProfileEnv} onChange={e => setAuthProfileEnv(e.target.value)} placeholder="default" />
                </div>
                <div className="form-group full">
                  <label>Mapping preset (save/load Bruno → Auth Broker mapping)</label>
                  <div className="flex" style={{ gap: 8, flexWrap: 'wrap' }}>
                    <select value={selectedPreset} onChange={e => applyMappingPreset(e.target.value)} style={{ minWidth: 220 }}>
                      <option value="">(select preset)</option>
                      {mappingPresets.map((p, i) => <option key={i} value={p.name}>{p.name}{p.collection_path ? ` — ${p.collection_path}` : ''}</option>)}
                    </select>
                    <input type="text" value={presetName} onChange={e => setPresetName(e.target.value)} placeholder="Preset name" style={{ minWidth: 180 }} />
                    <button className="btn btn-sm" onClick={saveMappingPreset} disabled={presetBusy}>{presetBusy ? '...' : 'Save preset'}</button>
                    <button className="btn btn-sm" onClick={deleteMappingPreset} disabled={presetBusy || (!selectedPreset && !presetName.trim())}>Delete</button>
                    <button className="btn btn-sm" onClick={loadMappingPresets} disabled={presetBusy}>Refresh</button>
                  </div>
                  <div className="small muted mt-8">Saves default/per-request Auth Broker mapping + env/profile-env (no secrets). Stored in <code>config/bruno_mappings.json</code>.</div>
                </div>
                <div className="form-group full">
                  <label>Extra variables (JSON, optional override — overrides table values)</label>
                  <textarea style={{ minHeight: 90 }} value={extraVars} onChange={e => setExtraVars(e.target.value)} spellCheck={false} />
                </div>
              </div>

              <div className="tabs" style={{ marginBottom: 14, paddingLeft: 0, paddingRight: 0 }}>
                <button type="button" className={`tab ${brunoPanelTab === 'requests' ? 'active' : ''}`} onClick={() => setBrunoPanelTab('requests')}>
                  Requests ({requests.length})
                </button>
                <button type="button" className={`tab ${brunoPanelTab === 'environments' ? 'active' : ''}`} onClick={() => setBrunoPanelTab('environments')}>
                  Environments ({envs.length})
                </button>
              </div>

              {brunoPanelTab === 'environments' && (
                <div>
              {envs.length > 0 && (
                <div className="mb-16">
                  <div className="flex" style={{ justifyContent: 'space-between', alignItems: 'baseline', gap: 12, flexWrap: 'wrap' }}>
                    <div>
                      <div className="small" style={{ fontWeight: 700, marginBottom: 4 }}>Environments (view / edit before run)</div>
                      <div className="small muted">Secrets from imported ZIPs are usually not included. Fill missing/secret values here (used as run overrides for the selected environment). Masked values (<code>***</code>) are not resent unless you enter an override.</div>
                    </div>
                    <div className="small muted">{envs.length} environment(s)</div>
                  </div>
                  <div style={{ display: 'grid', gap: 12, marginTop: 10 }}>
                    {envs.map((e, idx) => {
                      const name = e.name || `env-${idx + 1}`
                      const isSelected = envName === name
                      const isOpen = !!envEditorOpen[name]
                      const varsObj = e.variables || {}
                      const secrets = Array.isArray(e.secrets) ? e.secrets : []
                      const allKeys = Array.from(new Set([...Object.keys(varsObj), ...secrets]))
                      const overrides = envOverrides[name] || {}
                      return (
                        <div key={name + idx} style={{ border: '1px solid var(--line)', borderRadius: 10, background: isSelected ? '#f8fbff' : '#fff' }}>
                          <div style={{ padding: '10px 12px', display: 'flex', justifyContent: 'space-between', gap: 10, alignItems: 'center', cursor: 'pointer', flexWrap: 'wrap' }} onClick={() => setEnvEditorOpen(p => ({ ...p, [name]: !p[name] }))}>
                            <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                              <strong style={{ fontSize: 13 }}>{name}</strong>
                              {isSelected && <Badge kind="green">selected</Badge>}
                              <Badge kind="gray">{allKeys.length} var(s)</Badge>
                              {secrets.length > 0 && <Badge kind="amber">{secrets.length} secret(s)</Badge>}
                            </div>
                            <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                              {!isSelected && <button className="btn btn-sm" onClick={(ev) => { ev.stopPropagation(); setEnvName(name) }}>Use for run</button>}
                              <span className="small muted">{isOpen ? 'Hide' : 'Show'}</span>
                            </div>
                          </div>
                          {isOpen && (
                            <div style={{ padding: '0 12px 12px 12px' }}>
                              {allKeys.length === 0 && <div className="small muted">No variables found in this environment file.</div>}
                              {allKeys.length > 0 && (
                                <div className="table-wrap">
                                  <table>
                                    <thead>
                                      <tr>
                                        <th>Variable</th>
                                        <th>Value (from file)</th>
                                        <th>Override for run</th>
                                        <th>Notes</th>
                                      </tr>
                                    </thead>
                                    <tbody>
                                      {allKeys.map((k) => {
                                        const fileVal = varsObj[k]
                                        const isSecret = secrets.includes(k) || fileVal === '***'
                                        const isMasked = fileVal === '***'
                                        const isMissing = fileVal === undefined || fileVal === null || String(fileVal) === ''
                                        const overrideVal = overrides[k] ?? ''
                                        return (
                                          <tr key={k}>
                                            <td className="mono small">{k}</td>
                                            <td className="small mono" style={{ maxWidth: 260, wordBreak: 'break-word' }}>
                                              {isMasked ? <span className="muted">*** (masked)</span> : (isMissing ? <span className="muted">(empty)</span> : String(fileVal))}
                                            </td>
                                            <td style={{ minWidth: 220 }}>
                                              <input
                                                type={isSecret ? 'password' : 'text'}
                                                value={overrideVal}
                                                placeholder={isSecret ? 'Enter secret / value for this run' : (isMissing ? 'Enter value' : 'Override (optional)')}
                                                onChange={(ev) => {
                                                  const v = ev.target.value
                                                  setEnvOverrides(prev => ({
                                                    ...prev,
                                                    [name]: { ...(prev[name] || {}), [k]: v }
                                                  }))
                                                }}
                                                onClick={(ev) => ev.stopPropagation()}
                                                style={{ width: '100%', fontSize: 12, padding: '6px 8px' }}
                                              />
                                            </td>
                                            <td className="small">
                                              {isSecret && <Badge kind="amber">secret</Badge>} {isMissing && !isMasked && <Badge kind="red">missing</Badge>} {isMasked && <span className="muted">set override to use</span>}
                                            </td>
                                          </tr>
                                        )
                                      })}
                                    </tbody>
                                  </table>
                                </div>
                              )}
                              <div className="small muted mt-8">Overrides apply only to the current run (sent as <code>environment_vars</code>). They are not written to the collection file.</div>
                            </div>
                          )}
                        </div>
                      )
                    })}
                  </div>
                </div>
              )}

                  {envs.length === 0 && <div className="small muted mb-16">No environments found in this collection.</div>}
                </div>
              )}

              {brunoPanelTab === 'requests' && (
                <>
              <div className="flex mb-16" style={{ justifyContent: 'space-between', gap: 12, flexWrap: 'wrap' }}>
                <div className="flex" style={{ gap: 12, flexWrap: 'wrap' }}>
                  <label className="small" style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                    <input type="checkbox" checked={stopOnFail} onChange={e => setStopOnFail(e.target.checked)} />
                    Stop on first failure/error
                  </label>
                  <label className="small" title="Runs pre-request, post-response and tests JavaScript in an isolated process: no network, no filesystem, empty environment, timeouts. Only enable for trusted collections." style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                    <input type="checkbox" checked={executeJs} disabled={!jsSandbox?.available} onChange={e => setExecuteJs(e.target.checked)} />
                    Run scripts in JS sandbox
                    {jsSandbox
                      ? (jsSandbox.available ? <span className="muted">(isolated: no network, no filesystem)</span> : <span style={{ color: 'var(--danger, #b00020)' }}>unavailable: {jsSandbox.reason}</span>)
                      : <span className="muted">(checking sandbox…)</span>}
                  </label>
                  <span className="small muted">{requests.filter(r => selected[r.rel_path || r.name]).length}/{requests.length} selected</span>
                </div>
                <div className="flex" style={{ gap: 8, flexWrap: 'wrap' }}>
                  <select value={folderFilter} onChange={e => setFolderFilter(e.target.value)} style={{ minWidth: 160 }}>
                    <option value="">All folders</option>
                    {availableFolders.map((f, i) => <option key={i} value={f}>{f}/</option>)}
                  </select>
                  <input type="text" value={filterText} onChange={e => setFilterText(e.target.value)} placeholder="Filter requests (name/path/method)" style={{ minWidth: 220 }} />
                  <button className="btn btn-sm" onClick={toggleAll}>{selectAll ? 'Deselect all' : 'Select all'}</button>
                  <button className="btn btn-sm" onClick={selectFailedOnly} disabled={!runResult || !(runResult.results||[]).some(r => r.status === 'failed' || r.status === 'error')}>Select failed only</button>
                  <button className="btn btn-sm" onClick={rerunFailed} disabled={running || previewing || !runResult || !(runResult.results||[]).some(r => r.status === 'failed' || r.status === 'error')}>Rerun failed</button>
                  <button className="btn btn-sm" onClick={() => run(null, { dryRun: true })} disabled={running || previewing || requests.length === 0}>{previewing ? 'Previewing...' : 'Preview (dry run)'}</button>
                  <button className="btn btn-primary" onClick={() => run()} disabled={running || previewing || requests.length === 0}>{running ? 'Running...' : 'Run selected'}</button>
                </div>
              </div>

              {(collection.warnings || []).length > 0 && (
                <Alert type="warn">{(collection.warnings || []).slice(0, 5).join(' | ')}</Alert>
              )}

              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th style={{ width: 36 }}><input type="checkbox" checked={selectAll} onChange={toggleAll} /></th>
                      <th>#</th>
                      <th>Name</th>
                      <th>Method</th>
                      <th>URL</th>
                      <th>Bruno auth</th>
                      <th>Auth Broker profile</th>
                      <th>Flags</th>
                      <th>Actions</th>
                    </tr>
                  </thead>
                  <tbody>
                    {filteredRequests.length === 0 && <tr><td colSpan="9"><Empty>{requests.length === 0 ? 'No HTTP requests found in this collection.' : 'No requests match the filter.'}</Empty></td></tr>}
                    {filteredRequests.map((r, i) => {
                      const key = r.rel_path || r.name
                      const mapped = requestAuthProfiles[key] || ''
                      const isReqOpen = !!expandedReq[key]
                      const hasBody = r.body !== undefined && r.body !== null && !(typeof r.body === 'string' && r.body.trim() === '') && !(typeof r.body === 'object' && !Array.isArray(r.body) && Object.keys(r.body || {}).length === 0 && !r.body_type)
                      const bodyDisplay = r.body_form && Object.keys(r.body_form).length > 0 ? r.body_form : r.body
                      return (
                        <React.Fragment key={key || i}>
                        <tr style={{ cursor: 'pointer' }} onClick={() => setExpandedReq(p => ({ ...p, [key]: !p[key] }))}>
                          <td onClick={(e) => e.stopPropagation()}><input type="checkbox" checked={!!selected[key]} onChange={() => toggleOne(key)} /></td>
                          <td className="small muted">{r.seq ?? (i + 1)}</td>
                          <td><strong>{r.name}</strong><div className="small muted">{r.rel_path}</div></td>
                          <td><Badge kind="blue">{r.method || '-'}</Badge></td>
                          <td className="small mono">{short(r.url, 60)}</td>
                          <td className="small">{r.auth_mode || 'inherit'}</td>
                          <td onClick={(e) => e.stopPropagation()}>
                            <select
                              value={mapped}
                              onChange={e => setRequestAuthProfiles(prev => ({ ...prev, [key]: e.target.value }))}
                              style={{ minWidth: 170, fontSize: 12, padding: '6px 8px' }}
                            >
                              <option value="">{authProfileDefault ? `(default: ${authProfileDefault})` : '(Bruno auth)'}</option>
                              {authProfiles.map((p, j) => <option key={j} value={p.profile}>{p.profile}</option>)}
                            </select>
                          </td>
                          <td className="small">
                            {r.has_assertions && <Badge kind="green">assert</Badge>} {r.has_tests && <Badge kind="amber">tests</Badge>} {r.has_scripts && <Badge kind="amber">script</Badge>}
                          </td>
                          <td onClick={(e) => e.stopPropagation()}>
                            <div className="flex" style={{ gap: 6, flexWrap: 'wrap' }}>
                              <button className="btn btn-sm" onClick={() => setExpandedReq(p => ({ ...p, [key]: !p[key] }))}>{isReqOpen ? 'Hide' : 'Details'}</button>
                              <button className="btn btn-sm" onClick={() => previewSingle(key)} disabled={running || previewing}>Preview</button>
                              <button className="btn btn-sm" onClick={() => runSingle(key)} disabled={running || previewing}>Run</button>
                            </div>
                          </td>
                        </tr>
                        {isReqOpen && (() => {
                          const activeTab = reqDetailTab[key] || 'params'
                          const setTab = (t) => setReqDetailTab(p => ({ ...p, [key]: t }))
                          const isEditing = !!editingReq[key]
                          const setEditing = (v) => setEditingReq(p => ({ ...p, [key]: v }))
                          const upd = (patch) => updateDraftRequest(key, patch)
                          const updKV = (field, newObj) => updateDraftRequest(key, { [field]: newObj })
                          const asObj = (v) => (v && typeof v === 'object' && !Array.isArray(v)) ? v : {}
                          const kvRows = (obj) => Object.entries(asObj(obj))
                          const setKV = (field, oldK, newK, newV) => {
                            const cur = { ...asObj(r[field]) }
                            // rebuild preserving order while renaming key
                            const next = {}
                            let replaced = false
                            for (const [k,val] of Object.entries(cur)) {
                              if (!replaced && k === oldK) {
                                next[newK] = newV
                                replaced = true
                              } else {
                                next[k] = val
                              }
                            }
                            if (!replaced) next[newK] = newV
                            updKV(field, next)
                          }
                          const addKV = (field) => {
                            const cur = { ...asObj(r[field]) }
                            let i = 1; let k = `key${i}`
                            while (Object.prototype.hasOwnProperty.call(cur, k)) { i++; k = `key${i}` }
                            cur[k] = ''
                            updKV(field, cur)
                          }
                          const delKV = (field, delK) => {
                            const cur = { ...asObj(r[field]) }
                            delete cur[delK]
                            updKV(field, cur)
                          }
                          const tabs = [
                            { id: 'params', label: 'Params', count: Object.keys(r.params || {}).length },
                            { id: 'headers', label: 'Headers', count: Object.keys(r.headers || {}).length },
                            { id: 'body', label: 'Body', count: (r.body_type || r.body_mode) ? null : null },
                            { id: 'auth', label: 'Auth' },
                            { id: 'vars', label: 'Vars' },
                            { id: 'scripts', label: 'Scripts/Tests' },
                            { id: 'assertions', label: 'Assertions', count: (r.assertions || []).length },
                          ]
                          if (r.docs || isEditing) tabs.push({ id: 'docs', label: 'Docs' })
                          return (
                          <tr>
                            <td colSpan="9" style={{ background: '#fafbfc', padding: 0 }}>
                              <div style={{ padding: '14px 14px 10px 14px' }}>
                                <div className="flex" style={{ justifyContent: 'space-between', gap: 8, flexWrap: 'wrap', marginBottom: 10 }}>
                                  <div className="flex" style={{ gap: 8, flexWrap: 'wrap', alignItems: 'center', flex: 1 }}>
                                    {isEditing ? (
                                      <>
                                        <select value={r.method || 'GET'} onChange={e => upd({ method: e.target.value })} style={{ width: 110, fontSize: 12, padding: '6px 8px' }}>
                                          {['GET','POST','PUT','PATCH','DELETE','HEAD','OPTIONS'].map(m => <option key={m} value={m}>{m}</option>)}
                                        </select>
                                        <input type="text" value={r.url || ''} onChange={e => upd({ url: e.target.value })} style={{ flex: 1, minWidth: 220, fontSize: 12, padding: '6px 8px' }} placeholder="https://..." />
                                      </>
                                    ) : (
                                      <>
                                        <Badge kind="blue">{r.method || '-'}</Badge>
                                        <span className="mono small" style={{ wordBreak: 'break-all' }}>{r.url || '(no url)'}</span>
                                      </>
                                    )}
                                  </div>
                                  <div className="flex" style={{ gap: 8, alignItems: 'center' }}>
                                    <button className="btn btn-sm" onClick={(e) => { e.stopPropagation(); setEditing(!isEditing) }}>{isEditing ? 'Done' : 'Edit'}</button>
                                    <span className="small muted">{isEditing ? 'Editing draft (save copy to persist)' : 'Click row/Details to close'}</span>
                                  </div>
                                </div>

                                <div className="tabs" style={{ marginBottom: 12, paddingLeft: 0, paddingRight: 0, background: 'transparent' }}>
                                  {tabs.map(t => (
                                    <button key={t.id} type="button" className={`tab ${activeTab === t.id ? 'active' : ''}`} onClick={(e) => { e.stopPropagation(); setTab(t.id) }}>
                                      {t.label}{typeof t.count === 'number' ? ` (${t.count})` : ''}
                                    </button>
                                  ))}
                                </div>

                                {activeTab === 'params' && (
                                  <div>
                                    <div className="small muted mb-8">Query parameters</div>
                                    {isEditing ? (
                                      <div>
                                        <div className="table-wrap">
                                          <table>
                                            <thead><tr><th>Name</th><th>Value</th><th style={{width:60}}></th></tr></thead>
                                            <tbody>
                                              {kvRows(r.params).map(([k,v], i) => (
                                                <tr key={i}>
                                                  <td><input type="text" value={k} onChange={e => setKV('params', k, e.target.value, v)} style={{ width:'100%', fontSize:12, padding:'6px 8px' }} /></td>
                                                  <td><input type="text" value={String(v ?? '')} onChange={e => setKV('params', k, k, e.target.value)} style={{ width:'100%', fontSize:12, padding:'6px 8px' }} /></td>
                                                  <td><button className="btn btn-sm" onClick={() => delKV('params', k)}>✕</button></td>
                                                </tr>
                                              ))}
                                              {kvRows(r.params).length === 0 && <tr><td colSpan="3" className="small muted">No params.</td></tr>}
                                            </tbody>
                                          </table>
                                        </div>
                                        <button className="btn btn-sm mt-8" onClick={() => addKV('params')}>+ Add param</button>
                                      </div>
                                    ) : (
                                      r.params && Object.keys(r.params).length > 0 ? <JsonBlock value={r.params} maxHeight={220} /> : <div className="small muted">(no params)</div>
                                    )}
                                  </div>
                                )}

                                {activeTab === 'params' && (
                                  <div>
                                    <div className="small muted mb-8">Path parameters (from :name in the URL)</div>
                                    {(() => {
                                      const names = ((r.url || '').split('?')[0].match(/(?<=\/):[A-Za-z_]\w*/g) || []).map(x => x.slice(1))
                                      const missing = names.filter(n => !Object.prototype.hasOwnProperty.call(r.path_params || {}, n))
                                      return names.length > 0 && missing.length > 0 ? <div className="small mt-8" style={{ color: 'var(--red)' }}>URL placeholders without a value: {missing.map(n => ':' + n).join(', ')}</div> : null
                                    })()}
                                    {isEditing ? (
                                      <div>
                                        <div className="table-wrap">
                                          <table>
                                            <thead><tr><th>Name</th><th>Value</th><th style={{width:60}}></th></tr></thead>
                                            <tbody>
                                              {kvRows(r.path_params).map(([k,v], i) => (
                                                <tr key={i}>
                                                  <td><input type="text" value={k} onChange={e => setKV('path_params', k, e.target.value, v)} style={{ width:'100%', fontSize:12, padding:'6px 8px' }} /></td>
                                                  <td><input type="text" value={String(v ?? '')} onChange={e => setKV('path_params', k, k, e.target.value)} style={{ width:'100%', fontSize:12, padding:'6px 8px' }} /></td>
                                                  <td><button className="btn btn-sm" onClick={() => delKV('path_params', k)}>✕</button></td>
                                                </tr>
                                              ))}
                                              {kvRows(r.path_params).length === 0 && <tr><td colSpan="3" className="small muted">No path params.</td></tr>}
                                            </tbody>
                                          </table>
                                        </div>
                                        <button className="btn btn-sm mt-8" onClick={() => addKV('path_params')}>+ Add param</button>
                                      </div>
                                    ) : (
                                      r.path_params && Object.keys(r.path_params).length > 0 ? <JsonBlock value={r.path_params} maxHeight={220} /> : <div className="small muted">(no path params)</div>
                                    )}
                                  </div>
                                )}

                                {activeTab === 'headers' && (
                                  <div>
                                    <div className="small muted mb-8">Request headers</div>
                                    {isEditing ? (
                                      <div>
                                        <div className="table-wrap">
                                          <table>
                                            <thead><tr><th>Name</th><th>Value</th><th style={{width:60}}></th></tr></thead>
                                            <tbody>
                                              {kvRows(r.headers).map(([k,v], i) => (
                                                <tr key={i}>
                                                  <td><input type="text" value={k} onChange={e => setKV('headers', k, e.target.value, v)} style={{ width:'100%', fontSize:12, padding:'6px 8px' }} /></td>
                                                  <td><input type="text" value={String(v ?? '')} onChange={e => setKV('headers', k, k, e.target.value)} style={{ width:'100%', fontSize:12, padding:'6px 8px' }} /></td>
                                                  <td><button className="btn btn-sm" onClick={() => delKV('headers', k)}>✕</button></td>
                                                </tr>
                                              ))}
                                              {kvRows(r.headers).length === 0 && <tr><td colSpan="3" className="small muted">No headers.</td></tr>}
                                            </tbody>
                                          </table>
                                        </div>
                                        <button className="btn btn-sm mt-8" onClick={() => addKV('headers')}>+ Add header</button>
                                      </div>
                                    ) : (
                                      r.headers && Object.keys(r.headers).length > 0 ? <JsonBlock value={r.headers} maxHeight={220} /> : <div className="small muted">(no headers)</div>
                                    )}
                                  </div>
                                )}

                                {activeTab === 'body' && (
                                  <div>
                                    <div className="flex" style={{ gap: 10, alignItems: 'center', marginBottom: 8, flexWrap: 'wrap' }}>
                                      <div className="small muted">Body type:</div>
                                      {isEditing ? (
                                        <select value={r.body_type || r.body_mode || 'none'} onChange={e => {
                                          const v = e.target.value
                                          const patch = { body_type: v === 'none' ? null : v, body_mode: v }
                                          if ((v === 'form-urlencoded' || v === 'multipart-form') && (!r.body_form || typeof r.body_form !== 'object')) patch.body_form = {}
                                          upd(patch)
                                        }} style={{ width: 200, fontSize: 12, padding: '6px 8px' }}>
                                          {['none','json','text','xml','graphql','form-urlencoded','multipart-form'].map(x => <option key={x} value={x}>{x}</option>)}
                                        </select>
                                      ) : <strong className="small">{r.body_type || r.body_mode || 'none'}</strong>}
                                    </div>
                                    {(['form-urlencoded','multipart-form'].includes((r.body_type || r.body_mode || '').toLowerCase())) ? (
                                      isEditing ? (
                                        <div>
                                          <div className="table-wrap">
                                            <table>
                                              <thead><tr><th>Key</th><th>Value</th><th style={{width:60}}></th></tr></thead>
                                              <tbody>
                                                {kvRows(r.body_form).map(([k,v], i) => (
                                                  <tr key={i}>
                                                    <td><input type="text" value={k} onChange={e => setKV('body_form', k, e.target.value, v)} style={{ width:'100%', fontSize:12, padding:'6px 8px' }} /></td>
                                                    <td><input type="text" value={String(v ?? '')} onChange={e => setKV('body_form', k, k, e.target.value)} style={{ width:'100%', fontSize:12, padding:'6px 8px' }} /></td>
                                                    <td><button className="btn btn-sm" onClick={() => delKV('body_form', k)}>✕</button></td>
                                                  </tr>
                                                ))}
                                                {kvRows(r.body_form).length === 0 && <tr><td colSpan="3" className="small muted">No form fields.</td></tr>}
                                              </tbody>
                                            </table>
                                          </div>
                                          <button className="btn btn-sm mt-8" onClick={() => addKV('body_form')}>+ Add field</button>
                                        </div>
                                      ) : (
                                        bodyDisplay !== undefined && bodyDisplay !== null && Object.keys(bodyDisplay || {}).length > 0 ? <JsonBlock value={bodyDisplay} maxHeight={260} /> : <div className="small muted">(no form fields)</div>
                                      )
                                    ) : (
                                      isEditing ? (
                                        <textarea value={typeof r.body === 'string' ? r.body : (r.body == null ? '' : JSON.stringify(r.body, null, 2))} onChange={e => upd({ body: e.target.value })} style={{ width:'100%', minHeight: 180, fontSize: 12, fontFamily: 'var(--mono, monospace)' }} placeholder="Request body..." />
                                      ) : (
                                        bodyDisplay !== undefined && bodyDisplay !== null && (typeof bodyDisplay !== 'object' || Object.keys(bodyDisplay || {}).length > 0 || Array.isArray(bodyDisplay)) ? (
                                          typeof bodyDisplay === 'string' ? <pre style={{ margin: 0, maxHeight: 260, overflow: 'auto', fontSize: 12 }}>{bodyDisplay}</pre> : <JsonBlock value={bodyDisplay} maxHeight={260} />
                                        ) : <div className="small muted">(no body)</div>
                                      )
                                    )}
                                    {(((r.body_type || r.body_mode || '').toLowerCase()) === 'graphql') && (
                                      <div style={{ marginTop: 10 }}>
                                        <div className="small" style={{ fontWeight: 700, marginBottom: 6 }}>GraphQL variables</div>
                                        {isEditing ? (
                                          <textarea value={r.body_graphql_vars || ''} onChange={e => upd({ body_graphql_vars: e.target.value })} style={{ width:'100%', minHeight: 120, fontSize: 12, fontFamily: 'var(--mono, monospace)' }} placeholder='{"id":"1"}' />
                                        ) : (
                                          r.body_graphql_vars ? <pre style={{ margin: 0, maxHeight: 180, overflow: 'auto', fontSize: 12 }}>{String(r.body_graphql_vars)}</pre> : <div className="small muted">(no variables)</div>
                                        )}
                                      </div>
                                    )}
                                  </div>
                                )}

                                {activeTab === 'auth' && (
                                  <div>
                                    <div className="small muted mb-8">Auth configuration (Bruno). Runtime may still be overridden by Auth Broker mapping.</div>
                                    {isEditing ? (
                                      <div className="grid-2">
                                        <div className="form-group">
                                          <label className="small">Auth mode/type</label>
                                          <select value={r.auth_mode || r.auth?.type || 'inherit'} onChange={e => {
                                            const mode = e.target.value
                                            const nextAuth = { ...(r.auth || {}), type: mode === 'inherit' ? (r.auth?.type || 'bearer') : mode }
                                            upd({ auth_mode: mode, auth: nextAuth })
                                          }} style={{ width:'100%', fontSize:12, padding:'6px 8px' }}>
                                            {['inherit','none','bearer','basic','apikey','oauth2','awsv4','digest','ntlm'].map(x => <option key={x} value={x}>{x}</option>)}
                                          </select>
                                        </div>
                                        <div className="form-group">
                                          <label className="small">Auth fields (JSON)</label>
                                          <textarea defaultValue={JSON.stringify(r.auth || {}, null, 2)} key={`auth-${key}-${isEditing}`} onChange={e => { try { upd({ auth: JSON.parse(e.target.value) }) } catch {} }} style={{ width:'100%', minHeight: 120, fontSize: 12, fontFamily: 'var(--mono, monospace)' }} />
                                          <div className="small muted mt-8">Edit JSON directly (token/username/password/key/value/placement etc.).</div>
                                        </div>
                                      </div>
                                    ) : (
                                      <JsonBlock value={{ mode: r.auth_mode || 'inherit', ...(r.auth || {}) }} maxHeight={220} />
                                    )}
                                  </div>
                                )}

                                {activeTab === 'vars' && (
                                  <div>
                                    <div className="small" style={{ fontWeight: 700, marginBottom: 6 }}>Pre-request vars</div>
                                    {isEditing ? (
                                      <textarea defaultValue={JSON.stringify(r.vars || {}, null, 2)} key={`vars-${key}-${isEditing}`} onChange={e => { try { upd({ vars: JSON.parse(e.target.value) }) } catch {} }} style={{ width:'100%', minHeight: 100, fontSize: 12, fontFamily: 'var(--mono, monospace)' }} />
                                    ) : (
                                      r.vars && Object.keys(r.vars).length > 0 ? <JsonBlock value={r.vars} maxHeight={160} /> : <div className="small muted mb-8">(none)</div>
                                    )}
                                    <div className="small" style={{ fontWeight: 700, marginBottom: 6, marginTop: 10 }}>Post-response vars (declarative extraction)</div>
                                    {isEditing ? (
                                      <textarea defaultValue={JSON.stringify(r.vars_post_response || {}, null, 2)} key={`vpr-${key}-${isEditing}`} onChange={e => { try { upd({ vars_post_response: JSON.parse(e.target.value) }) } catch {} }} style={{ width:'100%', minHeight: 100, fontSize: 12, fontFamily: 'var(--mono, monospace)' }} />
                                    ) : (
                                      r.vars_post_response && Object.keys(r.vars_post_response).length > 0 ? <JsonBlock value={r.vars_post_response} maxHeight={160} /> : <div className="small muted mb-8">(none) — use this or script-lite <code>bru.setVar(...)</code> for chaining.</div>
                                    )}
                                  </div>
                                )}

                                {activeTab === 'scripts' && (() => {
                                  const sTab = reqScriptTab[key] || (r.scripts?.pre_request ? 'pre' : (r.scripts?.post_response ? 'post' : 'tests'))
                                  const setSTab = (t) => setReqScriptTab(p => ({ ...p, [key]: t }))
                                  const hasPre = !!r.scripts?.pre_request
                                  const hasPost = !!r.scripts?.post_response
                                  const hasTests = !!r.tests
                                  return (
                                  <div>
                                    <div className="small muted mb-8">{executeJs ? 'JS sandbox is enabled for runs: scripts execute in an isolated process (no network, no filesystem).' : 'Script-lite runs common patterns (set/get var, simple assertions, header set). Enable "Run scripts in JS sandbox" for full JavaScript.'}</div>
                                    <div className="tabs" style={{ marginBottom: 10, paddingLeft: 0, paddingRight: 0, background: 'transparent' }}>
                                      {[
                                        { id: 'pre', label: `Pre-request${hasPre ? ' •' : ''}` },
                                        { id: 'post', label: `Post-response${hasPost ? ' •' : ''}` },
                                        { id: 'tests', label: `Tests${hasTests ? ' •' : ''}` },
                                      ].map(t => (
                                        <button key={t.id} type="button" className={`tab ${sTab === t.id ? 'active' : ''}`} onClick={(e) => { e.stopPropagation(); setSTab(t.id) }}>{t.label}</button>
                                      ))}
                                    </div>
                                    {sTab === 'pre' && (
                                      isEditing
                                        ? <textarea value={r.scripts?.pre_request || ''} onChange={e => upd({ scripts: { ...(r.scripts || {}), pre_request: e.target.value } })} style={{ width:'100%', minHeight: 180, fontSize: 12, fontFamily: 'var(--mono, monospace)' }} />
                                        : (hasPre ? <pre style={{ margin: 0, maxHeight: 240, overflow: 'auto', fontSize: 12 }}>{r.scripts.pre_request}</pre> : <div className="small muted">(no pre-request script)</div>)
                                    )}
                                    {sTab === 'post' && (
                                      isEditing
                                        ? <textarea value={r.scripts?.post_response || ''} onChange={e => upd({ scripts: { ...(r.scripts || {}), post_response: e.target.value } })} style={{ width:'100%', minHeight: 180, fontSize: 12, fontFamily: 'var(--mono, monospace)' }} />
                                        : (hasPost ? <pre style={{ margin: 0, maxHeight: 240, overflow: 'auto', fontSize: 12 }}>{r.scripts.post_response}</pre> : <div className="small muted">(no post-response script)</div>)
                                    )}
                                    {sTab === 'tests' && (
                                      isEditing
                                        ? <textarea value={r.tests || ''} onChange={e => upd({ tests: e.target.value })} style={{ width:'100%', minHeight: 180, fontSize: 12, fontFamily: 'var(--mono, monospace)' }} />
                                        : (hasTests ? <pre style={{ margin: 0, maxHeight: 240, overflow: 'auto', fontSize: 12 }}>{r.tests}</pre> : <div className="small muted">(no tests)</div>)
                                    )}
                                  </div>
                                  )
                                })()}

                                {activeTab === 'assertions' && (
                                  <div>
                                    {isEditing ? (
                                      <div>
                                        <div className="small muted mb-8">Edit assertions as JSON array: [{`{"expression":"res.status","operator":"eq 200"}`}]</div>
                                        <textarea defaultValue={JSON.stringify(r.assertions || [], null, 2)} key={`assert-${key}-${isEditing}`} onChange={e => { try { upd({ assertions: JSON.parse(e.target.value) }) } catch {} }} style={{ width:'100%', minHeight: 160, fontSize: 12, fontFamily: 'var(--mono, monospace)' }} />
                                      </div>
                                    ) : (
                                      (r.assertions || []).length > 0 ? (
                                        <div className="table-wrap">
                                          <table>
                                            <thead><tr><th>Expression</th><th>Operator</th></tr></thead>
                                            <tbody>
                                              {(r.assertions || []).map((a, j) => (
                                                <tr key={j}><td className="mono small">{a.expression}</td><td className="small">{a.operator}</td></tr>
                                              ))}
                                            </tbody>
                                          </table>
                                        </div>
                                      ) : <div className="small muted">No declarative assertions.</div>
                                    )}
                                  </div>
                                )}

                                {activeTab === 'docs' && (
                                  <div>
                                    {isEditing ? (
                                      <textarea value={r.docs || ''} onChange={e => upd({ docs: e.target.value })} style={{ width:'100%', minHeight: 140, fontSize: 12 }} placeholder="Docs / notes..." />
                                    ) : (
                                      r.docs ? <pre style={{ margin: 0, maxHeight: 220, overflow: 'auto', fontSize: 12, whiteSpace: 'pre-wrap' }}>{r.docs}</pre> : <div className="small muted">(no docs)</div>
                                    )}
                                  </div>
                                )}
                              </div>
                            </td>
                          </tr>
                          )
                        })()}
                        </React.Fragment>
                      )
                    })}
                  </tbody>
                </table>
              </div>
                </>
              )}
            </div>
          </div>

          {runResultsPanel}
        </div>
      )}

      {!collection && runResultsPanel}
      <div className="panel">
        <div className="panel-header">
          <div>
            <h2 className="panel-title">Recent Bruno runs</h2>
            <p className="panel-sub">Saved run reports from the UI and CLI (`reports/bruno/`). Click a row to load it.</p>
          </div>
          <button className="btn btn-sm" onClick={loadBrunoReports} disabled={reportsLoading}>{reportsLoading ? 'Loading...' : 'Refresh'}</button>
        </div>
        <div className="panel-body" style={{ paddingTop: 0 }}>
          {brunoReports.length === 0 ? (
            <div className="small muted">No Bruno run reports yet.</div>
          ) : (
            <div className="table-wrap">
              <table>
                <thead><tr><th>When</th><th>Collection</th><th>Env</th><th>Result</th><th>Counts</th><th>Report</th></tr></thead>
                <tbody>
                  {brunoReports.map((rep, i) => (
                    <tr key={rep.path || i} style={{ cursor: 'pointer' }} onClick={async () => {
                      try {
                        const r = await api.get(`/api/bruno/report?path=${encodeURIComponent(rep.path)}`)
                        setRunResult({ ...(r.report || {}), report_path: r.path || rep.path })
                        setExpanded({})
                        setMsg(`Loaded run report: ${rep.path}`)
                        setTimeout(() => resultsRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' }), 50)
                      } catch (e) { setErr(e.message) }
                    }}>
                      <td className="small muted">{rep.started_at ? new Date(rep.started_at).toLocaleString() : '-'}</td>
                      <td className="small" style={{ fontWeight: 600 }}>{rep.name || '-'}</td>
                      <td className="small">{rep.environment || 'default'}</td>
                      <td><StatusBadge status={(rep.ok && !(rep.counts?.failed) && !(rep.counts?.error)) ? 'passed' : 'failed'} /></td>
                      <td className="small muted">{rep.counts ? `${rep.counts.passed||0}/${rep.counts.total||0} passed` : '-'}</td>
                      <td className="small mono muted">{rep.path}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </div>
    </div>
  )
}


function ContractsPage() {
  const [specs, setSpecs] = useState([])
  const [loading, setLoading] = useState(true)
  const [err, setErr] = useState(null)
  const [msg, setMsg] = useState(null)
  const [selectedPath, setSelectedPath] = useState('')
  const [specDetail, setSpecDetail] = useState(null)
  const [tab, setTab] = useState('view')

  // validate
  const [vMethod, setVMethod] = useState('POST')
  const [vPath, setVPath] = useState('/api/orders')
  const [vStatus, setVStatus] = useState(200)
  const [vOpId, setVOpId] = useState('')
  const [vBody, setVBody] = useState('{\n  \n}')
  const [vResult, setVResult] = useState(null)
  const [vLoading, setVLoading] = useState(false)

  // diff
  const [oldSpec, setOldSpec] = useState('contracts/orders/openapi.yaml')
  const [newSpec, setNewSpec] = useState('contracts/orders/openapi_v2_breaking.yaml')
  const [diffResult, setDiffResult] = useState(null)
  const [diffLoading, setDiffLoading] = useState(false)

  // generate
  const [gService, setGService] = useState('orders')
  const [gAuth, setGAuth] = useState('orders_api')
  const [gEnv, setGEnv] = useState('staging')
  const [gResult, setGResult] = useState(null)
  const [gLoading, setGLoading] = useState(false)

  const load = async () => {
    setLoading(true); setErr(null)
    try {
      const r = await api.get('/api/contracts?root_dir=contracts')
      const items = r.services || []
      setSpecs(items)
      if (!selectedPath && items.length) {
        setSelectedPath(items[0].path)
        await loadSpec(items[0].path)
      }
    } catch (e) { setErr(e.message) }
    finally { setLoading(false) }
  }

  const loadSpec = async (path) => {
    setSelectedPath(path)
    setErr(null)
    try {
      const r = await api.get(`/api/contracts/spec?path=${encodeURIComponent(path)}`)
      setSpecDetail(r)
      // prefill validate fields
      if ((r.operations || []).length) {
        const op = r.operations[0]
        setVMethod(op.method); setVPath(op.path); setVOpId(op.operationId || '')
        const okStatus = (op.responses || []).find(s => String(s).startsWith('2')) || '200'
        setVStatus(Number(okStatus) || 200)
      }
    } catch (e) { setErr(e.message) }
  }

  useEffect(() => { load() }, []) // eslint-disable-line

  const runValidate = async () => {
    setVLoading(true); setVResult(null); setErr(null)
    try {
      let body = null
      if (vBody.trim()) body = JSON.parse(vBody)
      const r = await api.post('/api/contracts/validate', {
        spec_path: selectedPath,
        status_code: Number(vStatus),
        body,
        operation_id: vOpId || undefined,
        method: vOpId ? undefined : vMethod,
        path: vOpId ? undefined : vPath,
      })
      setVResult(r.result)
    } catch (e) { setErr(e.message) }
    finally { setVLoading(false) }
  }

  const runDiff = async () => {
    setDiffLoading(true); setDiffResult(null); setErr(null)
    try {
      const r = await api.post('/api/contracts/diff', { old_spec_path: oldSpec, new_spec_path: newSpec })
      setDiffResult(r)
    } catch (e) { setErr(e.message) }
    finally { setDiffLoading(false) }
  }

  const runGenerate = async () => {
    setGLoading(true); setGResult(null); setErr(null)
    try {
      const r = await api.post('/api/contracts/generate', { spec_path: selectedPath, service_name: gService, auth_profile: gAuth, env: gEnv, max_operations: 20 })
      setGResult(r)
    } catch (e) { setErr(e.message) }
    finally { setGLoading(false) }
  }

  return (
    <div>
      <PageHeader title="Contracts" sub="Manage OpenAPI specs, validate responses, diff breaking changes, and generate flow skeletons." actions={<button className="btn" onClick={load} disabled={loading}>Reload</button>} />
      <Alert type="error">{err}</Alert>
      <Alert type="success">{msg}</Alert>

      <div className="split">
        <div className="list-pane">
          <div className="panel-header"><h2 className="panel-title">Specs</h2></div>
          {specs.length === 0 && <Empty>No specs found in <code>contracts/</code>.</Empty>}
          {specs.map(s => (
            <div key={s.path} className={`list-item ${selectedPath === s.path ? 'active' : ''}`} onClick={() => loadSpec(s.path)}>
              <div className="list-item-title">{s.service}</div>
              <div className="list-item-sub">{s.path}</div>
              <div className="list-item-meta">
                {s.info?.version && <Badge kind="blue">v{s.info.version}</Badge>}
                {s.info?.title && <Badge kind="gray">{short(s.info.title, 24)}</Badge>}
              </div>
            </div>
          ))}
        </div>

        <div className="panel">
          <div className="panel-header">
            <div>
              <h2 className="panel-title">{specDetail?.info?.title || selectedPath || 'Select a spec'}</h2>
              <p className="panel-sub">{selectedPath} {specDetail?.info?.version ? `• v${specDetail.info.version}` : ''}</p>
            </div>
          </div>
          <div className="tabs">
            {[['view','View'],['validate','Validate'],['diff','Diff'],['generate','Generate flow']].map(([k,l]) => (
              <button key={k} className={`tab ${tab===k?'active':''}`} onClick={() => setTab(k)}>{l}</button>
            ))}
          </div>
          <div className="panel-body">
            {tab === 'view' && (
              <>
                <div className="stat-row">
                  <div className="stat-pill"><strong>Operations</strong> {(specDetail?.operations || []).length}</div>
                  <div className="stat-pill"><strong>OpenAPI</strong> {specDetail?.info ? (specDetail?.content?.match(/openapi:\s*["']?([^"'\n]+)/)?.[1] || 'spec') : '-'}</div>
                </div>
                <div className="table-wrap mb-16">
                  <table>
                    <thead><tr><th>Method</th><th>Path</th><th>Operation ID</th><th>Responses</th></tr></thead>
                    <tbody>
                      {(specDetail?.operations || []).map((op, i) => (
                        <tr key={i} style={{ cursor: 'pointer' }} onClick={() => { setVMethod(op.method); setVPath(op.path); setVOpId(op.operationId || ''); const ok = (op.responses||[]).find(s=>String(s).startsWith('2')); if (ok) setVStatus(Number(ok)||200); setTab('validate'); }}>
                          <td><Badge kind="blue">{op.method}</Badge></td>
                          <td className="mono">{op.path}</td>
                          <td>{op.operationId || '-'}</td>
                          <td className="small">{(op.responses||[]).join(', ')}</td>
                        </tr>
                      ))}
                      {(!specDetail?.operations || specDetail.operations.length === 0) && <tr><td colSpan="4"><Empty>Select a spec to view operations.</Empty></td></tr>}
                    </tbody>
                  </table>
                </div>
                <details>
                  <summary className="small" style={{ cursor:'pointer', marginBottom: 8 }}>Spec source</summary>
                  <textarea className="tall" value={specDetail?.content || ''} readOnly spellCheck={false} />
                </details>
              </>
            )}

            {tab === 'validate' && (
              <>
                <p className="small mb-16">Validate a response body against the selected spec operation. Useful for checking captured responses or contract drift.</p>
                <div className="form-grid mb-16">
                  <div className="form-group"><label>Method</label><input type="text" value={vMethod} onChange={e=>setVMethod(e.target.value)} /></div>
                  <div className="form-group"><label>Path</label><input type="text" value={vPath} onChange={e=>setVPath(e.target.value)} /></div>
                  <div className="form-group"><label>Status code</label><input type="number" value={vStatus} onChange={e=>setVStatus(e.target.value)} /></div>
                  <div className="form-group"><label>Operation ID (optional)</label><input type="text" value={vOpId} onChange={e=>setVOpId(e.target.value)} placeholder="createOrder" /></div>
                  <div className="form-group full"><label>Response body (JSON)</label><textarea className="medium" value={vBody} onChange={e=>setVBody(e.target.value)} spellCheck={false} /></div>
                </div>
                <button className="btn btn-primary" onClick={runValidate} disabled={vLoading || !selectedPath}>{vLoading ? 'Validating...' : 'Validate response'}</button>
                {vResult && (
                  <div className="mt-16">
                    <Alert type={vResult.ok ? 'success' : 'error'}>{vResult.ok ? 'Response conforms to contract.' : `Contract validation failed (${vResult.error_count || 0} error(s)).`}</Alert>
                    <JsonBlock value={vResult} maxHeight={320} />
                  </div>
                )}
              </>
            )}

            {tab === 'diff' && (
              <>
                <p className="small mb-16">Compare two spec versions. Breaking changes are flagged for CI gating.</p>
                <div className="form-grid mb-16">
                  <div className="form-group"><label>Old spec</label><input type="text" value={oldSpec} onChange={e=>setOldSpec(e.target.value)} /></div>
                  <div className="form-group"><label>New spec</label><input type="text" value={newSpec} onChange={e=>setNewSpec(e.target.value)} /></div>
                </div>
                <button className="btn btn-primary" onClick={runDiff} disabled={diffLoading}>{diffLoading ? 'Diffing...' : 'Run diff'}</button>
                {diffResult && (
                  <div className="mt-16">
                    <Alert type={diffResult.report?.summary?.has_breaking ? 'error' : 'success'}>
                      Breaking: {diffResult.report?.summary?.breaking ?? 0} | Non-breaking: {diffResult.report?.summary?.non_breaking ?? 0} | Info: {diffResult.report?.summary?.info ?? 0}
                    </Alert>
                    <pre className="code-block light" style={{ maxHeight: 420 }}>{diffResult.markdown}</pre>
                  </div>
                )}
              </>
            )}

            {tab === 'generate' && (
              <>
                <p className="small mb-16">Generate a deterministic flow skeleton from the selected spec. Review and enrich before use.</p>
                <div className="form-grid mb-16">
                  <div className="form-group"><label>Service name</label><input type="text" value={gService} onChange={e=>setGService(e.target.value)} /></div>
                  <div className="form-group"><label>Auth profile</label><input type="text" value={gAuth} onChange={e=>setGAuth(e.target.value)} /></div>
                  <div className="form-group"><label>Environment</label><input type="text" value={gEnv} onChange={e=>setGEnv(e.target.value)} /></div>
                </div>
                <button className="btn btn-primary" onClick={runGenerate} disabled={gLoading || !selectedPath}>{gLoading ? 'Generating...' : 'Generate flow skeleton'}</button>
                {gResult && (
                  <div className="mt-16">
                    <Alert type="success">Draft flow generated ({(gResult.flow?.steps || []).length} steps). Review required.</Alert>
                    <textarea className="tall" value={gResult.yaml || ''} readOnly spellCheck={false} style={{ minHeight: 360 }} />
                  </div>
                )}
              </>
            )}
          </div>
        </div>
      </div>
    </div>
  )
}

/* ---------------- Test Data ---------------- */
function DataPage() {
  const [seed, setSeed] = useState(42)
  const [specPath, setSpecPath] = useState('contracts/orders/openapi.yaml')
  const [opId, setOpId] = useState('createOrder')
  const [genResult, setGenResult] = useState(null)
  const [genLoading, setGenLoading] = useState(false)
  const [schemaInput, setSchemaInput] = useState(JSON.stringify({
    type: "object",
    required: ["name", "email", "age"],
    properties: {
      name: { type: "string" },
      email: { type: "string", format: "email" },
      age: { type: "integer", minimum: 18, maximum: 90 },
      active: { type: "boolean" }
    }
  }, null, 2))
  const [maskInput, setMaskInput] = useState(JSON.stringify({
    customerId: "CUST-999",
    name: "Asha Patel",
    email: "asha.patel@realcorp.example",
    phone: "+91-9876543210",
    address: "12 MG Road, Kolkata",
    orderId: "ORD-555",
    notes: "VIP customer"
  }, null, 2))
  const [maskMode, setMaskMode] = useState('anonymize')
  const [maskResult, setMaskResult] = useState(null)
  const [maskLoading, setMaskLoading] = useState(false)
  const [err, setErr] = useState(null)

  const generateFromSpec = async () => {
    setGenLoading(true); setErr(null); setGenResult(null)
    try {
      const r = await api.post('/api/data/generate', { spec_path: specPath, operation_id: opId || undefined, seed: Number(seed) })
      setGenResult(r)
    } catch (e) { setErr(e.message) }
    finally { setGenLoading(false) }
  }

  const generateSample = async () => {
    setGenLoading(true); setErr(null); setGenResult(null)
    try {
      const r = await api.post('/api/data/generate', { seed: Number(seed) })
      setGenResult(r)
    } catch (e) { setErr(e.message) }
    finally { setGenLoading(false) }
  }

  const generateFromSchema = async () => {
    setGenLoading(true); setErr(null); setGenResult(null)
    try {
      const schema = JSON.parse(schemaInput)
      const r = await api.post('/api/data/generate', { json_schema: schema, seed: Number(seed) })
      setGenResult(r)
    } catch (e) { setErr(e.message) }
    finally { setGenLoading(false) }
  }

  const runMask = async () => {
    setMaskLoading(true); setErr(null); setMaskResult(null)
    try {
      const data = JSON.parse(maskInput)
      const r = await api.post('/api/data/mask', { data, mode: maskMode })
      setMaskResult(r)
    } catch (e) { setErr(e.message) }
    finally { setMaskLoading(false) }
  }

  return (
    <div>
      <PageHeader title="Test Data Factory" sub="Generate deterministic, cross-component test data and mask/anonymize PII from real-env records." />
      <Alert type="error">{err}</Alert>

      <div className="panel">
        <div className="panel-header">
          <div><h2 className="panel-title">Generate data</h2><p className="panel-sub">Schema-aware generation from OpenAPI or JSON schema, or a sample cross-component dataset (customer → order → invoice → payment).</p></div>
        </div>
        <div className="panel-body">
          <div className="form-grid mb-16">
            <div className="form-group"><label>Seed (deterministic)</label><input type="number" value={seed} onChange={e=>setSeed(e.target.value)} /></div>
            <div className="form-group"><label>Spec path (for schema-aware)</label><input type="text" value={specPath} onChange={e=>setSpecPath(e.target.value)} /></div>
            <div className="form-group"><label>Operation ID</label><input type="text" value={opId} onChange={e=>setOpId(e.target.value)} placeholder="createOrder" /></div>
          </div>
          <div className="flex">
            <button className="btn btn-primary" onClick={generateFromSpec} disabled={genLoading}>{genLoading ? 'Generating...' : 'Generate from spec'}</button>
            <button className="btn" onClick={generateSample} disabled={genLoading}>Generate sample dataset</button>
          </div>
          <div className="form-group mt-16">
            <label>JSON schema (for schema-based generation)</label>
            <textarea style={{ minHeight: 160 }} value={schemaInput} onChange={e=>setSchemaInput(e.target.value)} spellCheck={false} />
          </div>
          <div className="flex mt-8">
            <button className="btn" onClick={generateFromSchema} disabled={genLoading}>{genLoading ? 'Generating...' : 'Generate from JSON schema'}</button>
          </div>
          {genResult && <div className="mt-16"><JsonBlock value={genResult.payload} maxHeight={420} /></div>}
        </div>
      </div>

      <div className="panel">
        <div className="panel-header">
          <div><h2 className="panel-title">PII masking / anonymization</h2><p className="panel-sub">Mask for logs/reports, or anonymize deterministically for reusable safe test data.</p></div>
        </div>
        <div className="panel-body">
          <div className="form-grid">
            <div className="form-group">
              <label>Input JSON</label>
              <textarea className="tall" style={{ minHeight: 260 }} value={maskInput} onChange={e=>setMaskInput(e.target.value)} spellCheck={false} />
            </div>
            <div className="form-group">
              <label>Output</label>
              {maskResult ? <JsonBlock value={maskResult.masked} maxHeight={260} /> : <div className="code-block light" style={{ minHeight: 260, color: 'var(--muted)' }}>Run masking to see output.</div>}
            </div>
          </div>
          <div className="toolbar mt-16" style={{ marginBottom: 0 }}>
            <div className="form-group" style={{ minWidth: 180 }}>
              <label>Mode</label>
              <select value={maskMode} onChange={e=>setMaskMode(e.target.value)}>
                <option value="anonymize">anonymize (deterministic fake values)</option>
                <option value="mask">mask (redact)</option>
              </select>
            </div>
            <button className="btn btn-primary" onClick={runMask} disabled={maskLoading}>{maskLoading ? 'Masking...' : 'Mask / Anonymize'}</button>
          </div>
        </div>
      </div>
    </div>
  )
}

/* ---------------- AI Copilot ---------------- */
function AIPage() {
  const [tab, setTab] = useState('triage')
  const [err, setErr] = useState(null)
  const [reports, setReports] = useState([])
  const [reportPath, setReportPath] = useState('')
  const [triageResult, setTriageResult] = useState(null)
  const [triageLoading, setTriageLoading] = useState(false)

  const [covSpec, setCovSpec] = useState('contracts/orders/openapi.yaml')
  const [covService, setCovService] = useState('orders')
  const [covFlow, setCovFlow] = useState('flows/create_order_e2e.yaml')
  const [covResult, setCovResult] = useState(null)
  const [covLoading, setCovLoading] = useState(false)

  const [askQ, setAskQ] = useState('what breaking changes were found in orders API v2 and what tests should we add?')
  const [askResult, setAskResult] = useState(null)
  const [askLoading, setAskLoading] = useState(false)

  const [diffOld, setDiffOld] = useState('contracts/orders/openapi.yaml')
  const [diffNew, setDiffNew] = useState('contracts/orders/openapi_v2_breaking.yaml')
  const [diffDraft, setDiffDraft] = useState(null)
  const [diffLoading, setDiffLoading] = useState(false)

  const [llmMode, setLlmMode] = useState('none') // none | configured | mock
  const [llmStatus, setLlmStatus] = useState(null)

  useEffect(() => {
    (async () => {
      try {
        const r = await api.get('/api/reports/runs')
        const runs = r.runs || []
        setReports(runs)
        const failed = runs.find(x => x.status === 'failed') || runs[0]
        if (failed) setReportPath(failed.report_path)
      } catch (e) { /* ignore */ }
    })()
    ;(async () => {
      try {
        const s = await api.get('/api/config/llm')
        setLlmStatus(s.llm || null)
        // default to configured mode if it is enabled and available
        if (s.llm && s.llm.enabled && s.llm.available) setLlmMode('configured')
      } catch (e) { /* ignore */ }
    })()
  }, [])

  const runTriage = async () => {
    if (!reportPath) { setErr('Select a report'); return }
    setTriageLoading(true); setErr(null); setTriageResult(null)
    try {
      const r = await api.post('/api/ai/triage', { report_path: reportPath, llm: llmMode })
      setTriageResult(r)
    } catch (e) { setErr(e.message) }
    finally { setTriageLoading(false) }
  }

  const runCoverage = async () => {
    setCovLoading(true); setErr(null); setCovResult(null)
    try {
      const r = await api.post('/api/ai/coverage', { spec_path: covSpec, service_name: covService || undefined, flow_paths: covFlow ? [covFlow] : [] })
      setCovResult(r.result)
    } catch (e) { setErr(e.message) }
    finally { setCovLoading(false) }
  }

  const runAsk = async () => {
    setAskLoading(true); setErr(null); setAskResult(null)
    try {
      const r = await api.post('/api/ai/ask', { question: askQ, top_k: 5, llm: llmMode })
      setAskResult(r.result)
    } catch (e) { setErr(e.message) }
    finally { setAskLoading(false) }
  }

  const runDiffDraft = async () => {
    setDiffLoading(true); setErr(null); setDiffDraft(null)
    try {
      const r = await api.post('/api/ai/draft-from-diff', { old_spec_path: diffOld, new_spec_path: diffNew })
      setDiffDraft(r.result)
    } catch (e) { setErr(e.message) }
    finally { setDiffLoading(false) }
  }

  return (
    <div>
      <PageHeader title="AI Copilot" sub="Grounded, review-gated assistance: triage failures, find coverage gaps, draft tests from diffs, ask questions over local artifacts." />
      <Alert type="error">{err}</Alert>

      <div className="panel">
        <div className="panel-header">
          <div>
            <h2 className="panel-title">AI mode</h2>
            <p className="panel-sub">Deterministic mode works with no model. Optionally use a configured LLM for richer summaries (redacted, review-gated).</p>
          </div>
          <div className="flex" style={{ alignItems: 'center' }}>
            {llmStatus && <Badge kind={llmStatus.enabled && llmStatus.available ? 'green' : 'gray'}>{llmStatus.enabled ? (llmStatus.available ? 'LLM configured' : 'LLM enabled but not ready') : 'no LLM configured'}</Badge>}
          </div>
        </div>
        <div className="panel-body">
          <div className="form-grid">
            <div className="form-group">
              <label>Provider mode for triage / ask</label>
              <select value={llmMode} onChange={e => setLlmMode(e.target.value)}>
                <option value="none">Deterministic (no LLM)</option>
                <option value="configured">Configured LLM (from Settings)</option>
                <option value="mock">Mock (demo placeholder)</option>
              </select>
              <div className="small mt-8 muted">
                {llmMode === 'configured'
                  ? (llmStatus?.enabled ? `Using configured provider: ${llmStatus.provider} / ${llmStatus.model || '(model not set)'} (${llmStatus.api_key_present ? 'API key env present' : 'API key env not set'})` : 'Configured LLM is disabled in Settings — deterministic fallback will be used.')
                  : llmMode === 'mock' ? 'Mock provider returns a deterministic placeholder (no external call).' : 'No model call. Uses grounded deterministic analysis.'}
              </div>
            </div>
            <div className="form-group">
              <label>Configured LLM status</label>
              <div className="small" style={{ padding: '10px 0' }}>
                {llmStatus ? (
                  <>
                    <div><strong>Provider:</strong> {llmStatus.provider || 'none'}</div>
                    <div><strong>Model:</strong> {llmStatus.model || '-'}</div>
                    <div><strong>Base URL:</strong> {llmStatus.base_url || '-'}</div>
                    <div><strong>Key env:</strong> {llmStatus.api_key_env || '-'} {llmStatus.api_key_present ? <Badge kind="green">present</Badge> : <Badge kind="amber">not set</Badge>}</div>
                    <div className="muted mt-8">{llmStatus.status}</div>
                  </>
                ) : <span className="muted">Loading...</span>}
              </div>
            </div>
          </div>
        </div>
      </div>

      <div className="panel">
        <div className="tabs">
          {[['triage','Failure triage'],['coverage','Coverage gaps'],['diff','Draft from diff'],['ask','Ask (grounded)']].map(([k,l]) => (
            <button key={k} className={`tab ${tab===k?'active':''}`} onClick={() => setTab(k)}>{l}</button>
          ))}
        </div>
        <div className="panel-body">
          {tab === 'triage' && (
            <>
              <p className="small mb-16">Deterministic triage based on flow report evidence (no secrets/PII sent to LLM). Classifies likely cause and suggests next actions.</p>
              <div className="form-grid mb-16">
                <div className="form-group full">
                  <label>Flow run report</label>
                  <select value={reportPath} onChange={e=>setReportPath(e.target.value)}>
                    <option value="">Select a report</option>
                    {reports.map((r, i) => <option key={i} value={r.report_path}>{r.status} — {r.flow_name} — {fmtTime(r.started_at)} — {r.report_path}</option>)}
                  </select>
                </div>
              </div>
              <button className="btn btn-primary" onClick={runTriage} disabled={triageLoading || !reportPath}>{triageLoading ? 'Triaging...' : 'Run triage'}</button>
              {triageResult && (
                <div className="mt-16">
                  <div className="stat-row">
                    <div className="stat-pill"><strong>Provider</strong> {triageResult.provider || 'unknown'}</div>
                    <div className="stat-pill"><strong>LLM used</strong> {triageResult.llm_used ? 'yes' : 'no (deterministic)'}</div>
                  </div>
                  {triageResult.markdown && <pre className="code-block light" style={{ maxHeight: 500 }}>{triageResult.markdown}</pre>}
                  <details className="mt-16"><summary className="small" style={{ cursor:'pointer' }}>Raw JSON</summary><JsonBlock value={triageResult.result} maxHeight={320} /></details>
                </div>
              )}
            </>
          )}

          {tab === 'coverage' && (
            <>
              <p className="small mb-16">Compare an OpenAPI spec against existing flows to find uncovered operations and missing negative/boundary cases.</p>
              <div className="form-grid mb-16">
                <div className="form-group"><label>Spec path</label><input type="text" value={covSpec} onChange={e=>setCovSpec(e.target.value)} /></div>
                <div className="form-group"><label>Service name</label><input type="text" value={covService} onChange={e=>setCovService(e.target.value)} /></div>
                <div className="form-group full"><label>Existing flow (optional)</label><input type="text" value={covFlow} onChange={e=>setCovFlow(e.target.value)} placeholder="flows/create_order_e2e.yaml" /></div>
              </div>
              <button className="btn btn-primary" onClick={runCoverage} disabled={covLoading}>{covLoading ? 'Analyzing...' : 'Analyze coverage'}</button>
              {covResult && (
                <div className="mt-16">
                  <div className="stat-row">
                    <div className="stat-pill"><strong>Service</strong> {covResult.service}</div>
                    <div className="stat-pill"><strong>Coverage</strong> {covResult.covered_operations}/{covResult.total_operations} ({covResult.coverage_percent}%)</div>
                    <div className="stat-pill"><strong>Suggestions</strong> {(covResult.suggestions||[]).length}</div>
                  </div>
                  <div className="table-wrap">
                    <table>
                      <thead><tr><th>Priority</th><th>Area</th><th>Operation</th><th>Suggestion</th></tr></thead>
                      <tbody>
                        {(covResult.suggestions||[]).map((s,i) => (
                          <tr key={i}>
                            <td><Badge kind={s.priority==='high'?'red':s.priority==='medium'?'amber':'gray'}>{s.priority}</Badge></td>
                            <td>{s.area}</td>
                            <td className="small">{s.related_operation || '-'}</td>
                            <td>{s.suggestion}<div className="small mt-8">{s.rationale}</div></td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
              )}
            </>
          )}

          {tab === 'diff' && (
            <>
              <p className="small mb-16">Generate review-gated test ideas from contract breaking changes.</p>
              <div className="form-grid mb-16">
                <div className="form-group"><label>Old spec</label><input type="text" value={diffOld} onChange={e=>setDiffOld(e.target.value)} /></div>
                <div className="form-group"><label>New spec</label><input type="text" value={diffNew} onChange={e=>setDiffNew(e.target.value)} /></div>
              </div>
              <button className="btn btn-primary" onClick={runDiffDraft} disabled={diffLoading}>{diffLoading ? 'Generating...' : 'Draft test ideas'}</button>
              {diffDraft && (
                <div className="mt-16">
                  <Alert type="info">Draft output (review required). Breaking: {diffDraft.diff_summary?.breaking}, Non-breaking: {diffDraft.diff_summary?.non_breaking}.</Alert>
                  <div className="table-wrap">
                    <table>
                      <thead><tr><th>Priority</th><th>Location</th><th>Change</th><th>Suggested test</th></tr></thead>
                      <tbody>
                        {(diffDraft.suggested_tests||[]).map((s,i) => (
                          <tr key={i}>
                            <td><Badge kind={s.priority==='high'?'red':'amber'}>{s.priority}</Badge></td>
                            <td className="small mono">{s.location}</td>
                            <td className="small">{s.change}</td>
                            <td>{s.test_idea}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
              )}
            </>
          )}

          {tab === 'ask' && (
            <>
              <p className="small mb-16">Ask a question grounded in local artifacts (contracts, flows, reports, config). Deterministic retrieval; no LLM required.</p>
              <div className="form-group mb-16">
                <label>Question</label>
                <textarea style={{ minHeight: 80 }} value={askQ} onChange={e=>setAskQ(e.target.value)} />
              </div>
              <button className="btn btn-primary" onClick={runAsk} disabled={askLoading || !askQ.trim()}>{askLoading ? 'Searching...' : 'Ask'}</button>
              {askResult && (
                <div className="mt-16">
                  <div className="stat-row">
                    <div className="stat-pill"><strong>Mode</strong> {askResult.mode}</div>
                    <div className="stat-pill"><strong>Citations</strong> {(askResult.citations||[]).length}</div>
                  </div>
                  <pre className="code-block light" style={{ maxHeight: 420 }}>{askResult.answer}</pre>
                </div>
              )}
            </>
          )}
        </div>
      </div>
    </div>
  )
}

/* ---------------- Reports ---------------- */
function ReportsPage() {
  const [runs, setRuns] = useState([])
  const [loading, setLoading] = useState(true)
  const [err, setErr] = useState(null)
  const [selected, setSelected] = useState(null)
  const [detail, setDetail] = useState(null)

  const load = async () => {
    setLoading(true); setErr(null)
    try {
      const r = await api.get('/api/reports/runs')
      setRuns(r.runs || [])
    } catch (e) { setErr(e.message) }
    finally { setLoading(false) }
  }

  const openRun = async (path) => {
    setSelected(path); setDetail(null); setErr(null)
    try {
      const r = await api.get(`/api/reports/run?path=${encodeURIComponent(path)}`)
      setDetail(r.report)
    } catch (e) { setErr(e.message) }
  }

  useEffect(() => { load() }, [])

  return (
    <div>
      <PageHeader title="Reports" sub="Browse flow run reports and captured artifacts. Use correlation IDs to trace across services." actions={<button className="btn" onClick={load} disabled={loading}>{loading ? 'Loading...' : 'Refresh'}</button>} />
      <Alert type="error">{err}</Alert>
      <div className="split">
        <div className="list-pane">
          <div className="panel-header"><h2 className="panel-title">Flow runs</h2></div>
          {runs.length === 0 && <Empty>No run reports found.</Empty>}
          {runs.map((r, i) => (
            <div key={i} className={`list-item ${selected === r.report_path ? 'active' : ''}`} onClick={() => openRun(r.report_path)}>
              <div className="list-item-title">{r.flow_name}</div>
              <div className="list-item-sub">{fmtTime(r.started_at)}</div>
              <div className="list-item-meta">
                <StatusBadge status={r.status} />
                <Badge kind="gray">{r.env || '-'}</Badge>
                {r.failed_step && <Badge kind="red">{r.failed_step}</Badge>}
              </div>
            </div>
          ))}
        </div>
        <div className="panel">
          <div className="panel-header">
            <div>
              <h2 className="panel-title">Report detail</h2>
              <p className="panel-sub">{selected || 'Select a run report'}</p>
            </div>
          </div>
          <div className="panel-body">
            {!detail && <Empty>Select a run to view details.</Empty>}
            {detail && (
              <>
                <div className="stat-row">
                  <div className="stat-pill"><strong>Flow</strong> {detail.flow_name}</div>
                  <div className="stat-pill"><strong>Status</strong> {detail.status}</div>
                  <div className="stat-pill"><strong>Env</strong> {detail.env}</div>
                  <div className="stat-pill"><strong>Duration</strong> {Math.round(detail.duration_ms || 0)} ms</div>
                  <div className="stat-pill"><strong>Correlation</strong> <span className="mono">{short(detail.correlation_id, 20)}</span></div>
                </div>
                <div className="table-wrap mb-16">
                  <table>
                    <thead><tr><th>Step</th><th>Phase</th><th>Status</th><th>HTTP</th><th>Assertions</th><th>Error</th></tr></thead>
                    <tbody>
                      {(detail.steps || []).map((s, i) => (
                        <tr key={i}>
                          <td><strong>{s.name}</strong></td>
                          <td>{s.phase}</td>
                          <td><StatusBadge status={s.status} /></td>
                          <td>{s.response_status ?? '-'}</td>
                          <td>{(s.assertions||[]).length ? `${(s.assertions||[]).filter(a=>a.passed).length}/${(s.assertions||[]).length}` : '-'}</td>
                          <td className="small" style={{ color: s.error ? 'var(--red)' : 'inherit' }}>{short(s.error, 140)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                <details>
                  <summary className="small" style={{ cursor:'pointer', marginBottom: 8 }}>Full report JSON</summary>
                  <JsonBlock value={detail} maxHeight={500} />
                </details>
              </>
            )}
          </div>
        </div>
      </div>
    </div>
  )
}

/* ---------------- Settings ---------------- */
function SettingsPage() {
  const [content, setContent] = useState('')
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [msg, setMsg] = useState(null)
  const [err, setErr] = useState(null)

  // LLM settings
  const [llm, setLlm] = useState({
    enabled: false,
    provider: 'openai_compatible',
    base_url: 'https://api.openai.com/v1',
    model: 'gpt-4o-mini',
    api_key_env: 'ATH_LLM_API_KEY',
    temperature: 0.2,
    timeout_seconds: 30,
  })
  const [llmStatus, setLlmStatus] = useState(null)
  const [llmSaving, setLlmSaving] = useState(false)
  const [llmTesting, setLlmTesting] = useState(false)
  const [llmTestResult, setLlmTestResult] = useState(null)

  const load = async () => {
    setLoading(true); setErr(null)
    try {
      const r = await api.get('/api/config/settings')
      setContent(r.content)
      if (r.llm) {
        setLlmStatus(r.llm)
        setLlm(prev => ({
          ...prev,
          enabled: !!r.llm.enabled,
          provider: r.llm.provider || prev.provider,
          base_url: r.llm.base_url || '',
          model: r.llm.model || '',
          api_key_env: r.llm.api_key_env || 'ATH_LLM_API_KEY',
          temperature: r.llm.temperature ?? 0.2,
          timeout_seconds: r.llm.timeout_seconds ?? 30,
        }))
      }
    } catch (e) { setErr(e.message) }
    finally { setLoading(false) }
  }
  useEffect(() => { load() }, [])

  const save = async () => {
    setSaving(true); setMsg(null); setErr(null)
    try {
      await api.put('/api/config/settings', { path: 'config/settings.yaml', content })
      setMsg('Settings saved.')
      await load()
    } catch (e) { setErr(e.message) }
    finally { setSaving(false) }
  }

  const saveLlm = async () => {
    setLlmSaving(true); setMsg(null); setErr(null); setLlmTestResult(null)
    try {
      const r = await api.put('/api/config/llm', {
        ...llm,
        temperature: Number(llm.temperature),
        timeout_seconds: Number(llm.timeout_seconds),
      })
      setLlmStatus(r.llm)
      setMsg('LLM settings saved to config/settings.yaml.')
      // refresh raw YAML view too
      const s = await api.get('/api/config/settings')
      setContent(s.content)
    } catch (e) { setErr(e.message) }
    finally { setLlmSaving(false) }
  }

  const testLlm = async () => {
    setLlmTesting(true); setLlmTestResult(null); setErr(null)
    try {
      const r = await api.post('/api/ai/test-llm', {})
      setLlmTestResult(r)
      if (r.llm) setLlmStatus(r.llm)
    } catch (e) { setErr(e.message) }
    finally { setLlmTesting(false) }
  }

  const setLlmField = (k, v) => setLlm(prev => ({ ...prev, [k]: v }))

  return (
    <div>
      <PageHeader title="Settings" sub="Environment/service config and optional AI (LLM) enhancement. Secrets stay in env vars — never in config." actions={<><button className="btn" onClick={load} disabled={loading}>Reload</button></>} />
      <Alert type="error">{err}</Alert>
      <Alert type="success">{msg}</Alert>

      <div className="panel">
        <div className="panel-header">
          <div>
            <h2 className="panel-title">AI / LLM configuration (optional)</h2>
            <p className="panel-sub">Enable an LLM for richer AI Copilot summaries/suggestions. Core testing works without it. The API key is read from an env var (name below) — the key value is never stored or shown.</p>
          </div>
          <div className="flex">
            {llmStatus && <Badge kind={llmStatus.available && llmStatus.enabled ? 'green' : (llmStatus.enabled ? 'amber' : 'gray')}>{llmStatus.enabled ? (llmStatus.available ? 'enabled' : 'enabled (not ready)') : 'disabled (deterministic mode)'}</Badge>}
          </div>
        </div>
        <div className="panel-body">
          <div className="form-grid mb-16">
            <div className="form-group">
              <label>Mode</label>
              <select value={llm.enabled ? 'enabled' : 'disabled'} onChange={e => setLlmField('enabled', e.target.value === 'enabled')}>
                <option value="disabled">Disabled — deterministic only (no model)</option>
                <option value="enabled">Enabled — use configured LLM for AI summaries</option>
              </select>
            </div>
            <div className="form-group">
              <label>Provider</label>
              <select value={llm.provider} onChange={e => setLlmField('provider', e.target.value)}>
                <option value="openai_compatible">OpenAI-compatible (/v1/chat/completions)</option>
                <option value="mock">Mock (deterministic placeholder, no external call)</option>
                <option value="none">None</option>
              </select>
            </div>
            <div className="form-group">
              <label>Base URL</label>
              <input type="text" value={llm.base_url} onChange={e => setLlmField('base_url', e.target.value)} placeholder="https://api.openai.com/v1" />
            </div>
            <div className="form-group">
              <label>Model</label>
              <input type="text" value={llm.model} onChange={e => setLlmField('model', e.target.value)} placeholder="gpt-4o-mini" />
            </div>
            <div className="form-group">
              <label>API key env var name (secret stays in env)</label>
              <input type="text" value={llm.api_key_env} onChange={e => setLlmField('api_key_env', e.target.value)} placeholder="ATH_LLM_API_KEY" />
              <div className="small mt-8">
                Key present in environment: {llmStatus ? (llmStatus.api_key_present ? <Badge kind="green">yes</Badge> : <Badge kind="amber">not set</Badge>) : <span className="muted">unknown</span>}
                <span className="muted"> (value never shown)</span>
              </div>
            </div>
            <div className="form-group">
              <label>Temperature</label>
              <input type="number" step="0.1" min="0" max="2" value={llm.temperature} onChange={e => setLlmField('temperature', e.target.value)} />
            </div>
            <div className="form-group">
              <label>Timeout (seconds)</label>
              <input type="number" min="1" max="300" value={llm.timeout_seconds} onChange={e => setLlmField('timeout_seconds', e.target.value)} />
            </div>
          </div>

          <div className="flex mb-16">
            <button className="btn btn-primary" onClick={saveLlm} disabled={llmSaving}>{llmSaving ? 'Saving...' : 'Save LLM settings'}</button>
            <button className="btn" onClick={testLlm} disabled={llmTesting}>{llmTesting ? 'Testing...' : 'Test LLM connection'}</button>
          </div>

          {llmStatus && <div className="small muted mb-16">Status: {llmStatus.status}</div>}

          {llmTestResult && (
            <Alert type={llmTestResult.ok ? 'success' : 'error'}>
              {llmTestResult.ok
                ? `LLM responded (${llmTestResult.provider} / ${llmTestResult.model}). Preview: ${llmTestResult.reply_preview || ''}`
                : `LLM test failed: ${llmTestResult.error || 'unknown error'}`}
            </Alert>
          )}

          <div className="small muted">
            Notes: LLM output is grounded in redacted local artifacts and is review-gated (never auto-applied). For local models (Ollama/vLLM) use an OpenAI-compatible base URL and a model name; API key may be optional.
          </div>
        </div>
      </div>

      <div className="panel">
        <div className="panel-header">
          <div><h2 className="panel-title">config/settings.yaml (raw)</h2><p className="panel-sub">Environments, service base URLs, reporting, and LLM block. Raw editor for advanced changes.</p></div>
          <button className="btn btn-primary" onClick={save} disabled={saving}>{saving ? 'Saving...' : 'Save YAML'}</button>
        </div>
        <div className="panel-body">
          <textarea className="tall" value={content} onChange={e => setContent(e.target.value)} spellCheck={false} />
        </div>
      </div>
    </div>
  )
}


/* ---------------- Impact ---------------- */
function ImpactPage() {
  const [service, setService] = useState('orders')
  const [result, setResult] = useState(null)
  const [err, setErr] = useState(null)
  const [loading, setLoading] = useState(false)
  const [specPath, setSpecPath] = useState('')
  const [diffRes, setDiffRes] = useState(null)

  const analyze = async () => {
    setLoading(true); setErr(null); setResult(null)
    try {
      const r = await api.get(`/api/reports/impact?service=${encodeURIComponent(service)}`)
      setResult(r.result || r)
    } catch (e) { setErr(e.message) }
    finally { setLoading(false) }
  }

  const analyzeDiff = async () => {
    if (!specPath) return
    setLoading(true); setErr(null); setDiffRes(null)
    try {
      const r = await api.post('/api/contracts/diff', { old_spec_path: 'contracts/orders/openapi.yaml', new_spec_path: specPath })
      // also compute impacted flows via service name
      const imp = await api.get(`/api/reports/impact?service=${encodeURIComponent(service)}`)
      const impResult = imp.result || imp
      setDiffRes({ report: r.report, impacted: impResult.impacted_flows || [] })
    } catch (e) { setErr(e.message) }
    finally { setLoading(false) }
  }

  useEffect(() => { analyze() }, [])

  return (
    <div>
      <PageHeader title="Impact Analysis" sub="See which flows are affected by a service/contract change. Use this before deploying or merging contract updates." />
      <Alert type="error">{err}</Alert>
      <div className="grid-2">
        <div className="panel">
          <div className="panel-header">
            <div><h2 className="panel-title">Impact by service</h2><p className="panel-sub">Find flows that touch a service.</p></div>
          </div>
          <div className="panel-body">
            <div className="form-group mb-16">
              <label>Service name</label>
              <div className="row">
                <input type="text" value={service} onChange={e=>setService(e.target.value)} placeholder="orders" />
                <button className="btn btn-primary" onClick={analyze} disabled={loading}>{loading ? 'Analyzing...' : 'Analyze'}</button>
              </div>
            </div>
            {result && (
              <>
                <div className="small mb-16">Impacted flows for <strong>{(result.changed_services||[]).join(', ') || service}</strong>: {result.impacted_count ?? (result.impacted_flows||[]).length}</div>
                {(result.impacted_flows||[]).length === 0 && <Empty>No flows reference this service.</Empty>}
                {(result.impacted_flows||[]).map((f,i) => (
                  <div key={i} className="flow-step" style={{ cursor: 'default' }}>
                    <div className="flow-step-name">{f.flow || f.name}</div>
                    <div className="flow-step-meta"><span>{f.path}</span>{f.reason ? <span> • {f.reason}</span> : null}</div>
                  </div>
                ))}
              </>
            )}
          </div>
        </div>
        <div className="panel">
          <div className="panel-header">
            <div><h2 className="panel-title">Contract change impact</h2><p className="panel-sub">Diff a changed spec and see impacted flows for the service.</p></div>
          </div>
          <div className="panel-body">
            <div className="form-group mb-16">
              <label>New/changed spec path (compared against contracts/orders/openapi.yaml)</label>
              <input type="text" value={specPath} onChange={e=>setSpecPath(e.target.value)} placeholder="contracts/orders/openapi_v2_breaking.yaml" />
            </div>
            <button className="btn" onClick={analyzeDiff} disabled={loading || !specPath}>Diff &amp; show impact</button>
            {diffRes && (
              <div className="mt-16">
                <div className="stat-row">
                  <div className="stat-pill"><strong>Breaking</strong> {diffRes.report?.summary?.breaking ?? 0}</div>
                  <div className="stat-pill"><strong>Non-breaking</strong> {diffRes.report?.summary?.non_breaking ?? 0}</div>
                  <div className="stat-pill"><strong>Impacted flows</strong> {(diffRes.impacted||[]).length}</div>
                </div>
                {(diffRes.impacted||[]).map((f,i) => <div key={i} className="small">• {f.flow || f.name} <span className="muted">({f.path})</span></div>)}
              </div>
            )}
            <div className="small mt-16 muted">Tip: use the Contracts page for full diff details and the AI Copilot to draft test ideas from a diff.</div>
          </div>
        </div>
      </div>
    </div>
  )
}
/* ---------------- App ---------------- */
const NAV = [
  { id: 'dashboard', label: 'Dashboard', icon: '▣', section: 'Overview' },
  { id: 'auth', label: 'Auth Profiles', icon: '🔐', section: 'Testing' },
  { id: 'flows', label: 'Flows', icon: '⟶', section: 'Testing' },
  { id: 'bruno', label: 'Bruno', icon: '◈', section: 'Testing' },
  { id: 'contracts', label: 'Contracts', icon: '⎘', section: 'Testing' },
  { id: 'data', label: 'Test Data', icon: '◌', section: 'Testing' },
  { id: 'ai', label: 'AI Copilot', icon: '✦', section: 'Intelligence' },
  { id: 'reports', label: 'Reports', icon: '☰', section: 'Intelligence' },
  { id: 'impact', label: 'Impact', icon: '◎', section: 'Intelligence' },
  { id: 'settings', label: 'Settings', icon: '⚙', section: 'System' },
]

export default function App() {
  const [page, setPage] = useState('dashboard')

  const renderPage = () => {
    switch (page) {
      case 'dashboard': return <DashboardPage />
      case 'auth': return <AuthPage />
      case 'flows': return <FlowsPage />
      case 'bruno': return <BrunoPage />
      case 'contracts': return <ContractsPage />
      case 'data': return <DataPage />
      case 'ai': return <AIPage />
      case 'reports': return <ReportsPage />
      case 'impact': return <ImpactPage />
      case 'settings': return <SettingsPage />
      default: return <DashboardPage />
    }
  }

  let lastSection = null

  return (
    <div className="app">
      <aside className="sidebar">
        <div className="brand">
          <div className="brand-title">API Test Hub</div>
          <div className="brand-sub">Multi-component API testing platform</div>
        </div>
        {NAV.map(item => {
          const showSection = item.section !== lastSection
          lastSection = item.section
          return (
            <React.Fragment key={item.id}>
              {showSection && <div className="nav-section">{item.section}</div>}
              <button className={`nav-item ${page === item.id ? 'active' : ''}`} onClick={() => setPage(item.id)}>
                <span className="nav-icon">{item.icon}</span>
                <span>{item.label}</span>
              </button>
            </React.Fragment>
          )
        })}
        <div style={{ marginTop: 'auto', padding: '14px 10px', fontSize: 11, color: '#6b7280', borderTop: '1px solid rgba(255,255,255,.08)' }}>
          Modules 1–6 built • Local workspace
        </div>
      </aside>
      <main className="main">
        {renderPage()}
      </main>
    </div>
  )
}
