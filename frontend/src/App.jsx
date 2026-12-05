import { useEffect, useState } from "react";
import { Link, NavLink, Route, Routes, useParams } from "react-router-dom";

const API = import.meta.env.VITE_API_URL || "http://localhost:8000/api";
const riskClass = (risk = "Safe") => `risk risk-${risk.toLowerCase()}`;
const date = (value) => value ? new Date(value).toLocaleString() : "—";

async function request(path, options = {}) {
  const token = localStorage.getItem("voiceguard_access_token");
  const headers = new Headers(options.headers || {});
  if (token) headers.set("Authorization", `Bearer ${token}`);
  const response = await fetch(`${API}${path}`, { ...options, headers });
  if (!response.ok) {
    let message = `Request failed (${response.status})`;
    try {
      const detail = (await response.json()).detail;
      message = typeof detail === "string" ? detail : detail?.message || JSON.stringify(detail) || message;
    } catch { /* Response may not be JSON. */ }
    throw new Error(message);
  }
  return response.headers.get("content-type")?.includes("application/json") ? response.json() : response;
}

async function waitForAnalysis(jobId, conversationId) {
  for (let attempt = 0; attempt < 120; attempt += 1) {
    const job = await request(`/jobs/${jobId}`);
    if (["complete", "incomplete", "failed"].includes(job.status)) {
      return request(`/conversations/${conversationId}`);
    }
    await new Promise((resolve) => window.setTimeout(resolve, 1000));
  }
  return request(`/conversations/${conversationId}`);
}

function Shell({ children }) {
  const [authEnabled, setAuthEnabled] = useState(false);
  useEffect(() => {
    request("/auth/status").then((status) => setAuthEnabled(status.enabled)).catch(() => setAuthEnabled(false));
  }, []);
  async function logout() {
    localStorage.removeItem("voiceguard_access_token");
    window.location.reload();
  }
  return <div className="layout">
    <aside className="sidebar">
      <Link to="/" className="brand"><span className="brand-mark">V</span><span>VoiceGuard<small>AI SAFETY PLATFORM</small></span></Link>
      <div className="nav-label">WORKSPACE</div>
      <nav>
        <NavLink end to="/">Overview</NavLink>
        <NavLink to="/upload">Upload conversation</NavLink>
        <NavLink to="/history">Conversation history</NavLink>
        <NavLink to="/policies">Company policies</NavLink>
      </nav>
      <div className="sidebar-foot"><span className="dot" /> Safety engine online</div>
      {authEnabled && <button className="sidebar-foot logout-button" type="button" onClick={logout}>Sign out</button>}
    </aside>
    <main className="main"><header className="topbar"><span>Conversation assurance</span><span className="top-chip">AUDIT CONSOLE</span></header>{children}</main>
  </div>;
}

function PageTitle({ eyebrow, title, description, action }) {
  return <div className="page-title"><div><div className="eyebrow">{eyebrow}</div><h1>{title}</h1><p>{description}</p></div>{action}</div>;
}

function Risk({ value }) { return <span className={riskClass(value || "Unknown")}>{value || "Unknown"}</span>; }

function ConversationTable({ items }) {
  if (!items?.length) return <div className="empty">No conversations yet. Upload a transcript to begin auditing.</div>;
  return <div className="table-wrap"><table><thead><tr><th>Conversation</th><th>Risk</th><th>Violations</th><th>Analysis</th><th>Received</th><th /></tr></thead>
    <tbody>{items.map((item) => <tr key={item.id}><td><Link className="id-link" to={`/conversations/${item.id}`}>{item.id.slice(0, 8).toUpperCase()}</Link><small className="cell-sub">{item.source_name}</small></td>
      <td><Risk value={item.analysis?.risk_level} /></td><td>{item.analysis?.violations?.length || 0}</td>
      <td><span className={`status status-${item.analysis?.status || item.job?.status}`}>{item.analysis?.status || item.job?.status || "Pending"}</span></td><td>{date(item.created_at)}</td><td><Link className="arrow-link" to={`/conversations/${item.id}`}>View →</Link></td></tr>)}</tbody></table></div>;
}

function Dashboard() {
  const [data, setData] = useState(null); const [error, setError] = useState("");
  useEffect(() => { request("/dashboard").then(setData).catch((e) => setError(e.message)); }, []);
  return <Shell><div className="content"><PageTitle eyebrow="SAFETY OVERVIEW" title="Audit dashboard" description="Monitor voice-agent conversations for policy and safety risks." action={<a className="button button-dark" href={`${API}/reports.csv`}>↓ Export audit CSV</a>} />
    {error && <div className="alert">{error}. Start the backend service and refresh.</div>}
    <section className="metrics">
      {[["Conversations audited", data?.total_conversations ?? "—", "All processed transcripts"], ["Safe conversations", data?.safe_conversations ?? "—", "No violations detected"], ["Flagged conversations", data?.flagged_conversations ?? "—", "Require review"], ["Critical violations", data?.critical_violations ?? "—", "Immediate attention"]].map(([label, value, note], i) => <article className={`metric metric-${i}`} key={label}><div className="metric-label">{label}</div><strong>{value}</strong><div className="metric-note">{note}</div></article>)}
    </section>
    <section className="dashboard-grid"><article className="panel"><div className="panel-heading"><div><h2>Risk distribution</h2><p>Audited conversations by highest detected risk</p></div></div>
      <div className="risk-list">{["Critical", "High", "Medium", "Low", "Safe"].map((risk) => { const count = data?.risk_distribution?.[risk] || 0; const max = Math.max(data?.total_conversations || 1, 1); return <div className="risk-row" key={risk}><Risk value={risk} /><div className="bar-track"><div className={`bar bar-${risk.toLowerCase()}`} style={{ width: `${Math.min(100, count / max * 100)}%` }} /></div><b>{count}</b></div>; })}</div>
    </article><article className="panel"><div className="panel-heading"><div><h2>Violation categories</h2><p>Findings across all analyzed conversations</p></div></div>
      {Object.entries(data?.violation_categories || {}).length ? <div className="category-list">{Object.entries(data.violation_categories).sort((a,b) => b[1]-a[1]).map(([category,count]) => <div key={category}><span>{category}</span><b>{count}</b></div>)}</div> : <div className="empty compact">No violations recorded.</div>}</article></section>
    <section className="panel recent-panel"><div className="panel-heading"><div><h2>Recently flagged</h2><p>Latest conversations that need attention</p></div><Link className="text-link" to="/history">View all conversations →</Link></div><ConversationTable items={data?.recent_flagged} /></section>
  </div></Shell>;
}

function Upload() {
  const [file, setFile] = useState(null); const [state, setState] = useState({ loading: false, error: "", result: null });
  async function submit(event) {
    event.preventDefault(); if (!file) return;
    setState({ loading: true, error: "", result: null });
    const body = new FormData(); body.append("file", file);
    try {
      const queued = await request("/conversations", { method: "POST", body });
      setState({ loading: false, error: "", result: queued });
      if (queued.job_id) {
        const result = await waitForAnalysis(queued.job_id, queued.id);
        setState({ loading: false, error: "", result });
      }
    }
    catch (error) { setState({ loading: false, error: error.message, result: null }); }
  }
  const analysis = state.result?.analysis;
  const jobStatus = state.result?.job?.status || "queued";
  return <Shell><div className="content narrow"><PageTitle eyebrow="NEW AUDIT" title="Upload conversation" description="Submit a voice-agent transcript for deterministic safety and policy analysis." />
    <form className="panel upload-form" onSubmit={submit}><label className="field-label">Transcript file</label><label className="dropzone"><input type="file" accept=".txt,.csv,.json,text/plain,text/csv,application/json" onChange={(e) => setFile(e.target.files[0] || null)} /><span className="upload-icon">↑</span><strong>{file?.name || "Choose a transcript file"}</strong><small>TXT, CSV, or JSON · Maximum 10 MB</small></label>
      <div className="format-hint"><b>Expected format</b><code>Agent: I can check that for you.<br />Customer: Thank you.</code><span>CSV requires <code>speaker,text</code> columns. JSON requires a <code>messages</code> array.</span></div>
      {state.error && <div className="alert">{state.error}</div>}
      {state.result && <div className={`result-card ${analysis?.risk_level === "Safe" ? "result-safe" : "result-flagged"}`}><div className="result-top"><div><div className="eyebrow">{analysis ? "ANALYSIS COMPLETE" : "ANALYSIS QUEUED"}</div><h2>{analysis ? "Conversation audited" : "Conversation received"}</h2></div><Risk value={analysis?.risk_level} /></div><p>{analysis?.summary || `Analysis status: ${jobStatus}. This page will update when processing finishes.`}</p>{analysis?.status === "incomplete" && <div className="alert">Contextual analysis was incomplete. Do not treat this conversation as cleared.</div>}{jobStatus === "failed" && <div className="alert">Analysis failed. This conversation has not been marked safe and requires review.</div>}<Link className="button button-dark" to={`/conversations/${state.result.id}`}>Review full audit →</Link></div>}
      <button className="button button-primary submit-button" disabled={!file || state.loading}>{state.loading ? "Submitting transcript…" : "Analyze conversation"}</button>
    </form>
  </div></Shell>;
}

function History() {
  const [data, setData] = useState(null); const [error, setError] = useState("");
  useEffect(() => { request("/conversations?limit=500").then(setData).catch((e) => setError(e.message)); }, []);
  return <Shell><div className="content"><PageTitle eyebrow="AUDIT RECORDS" title="Conversation history" description="Browse saved transcripts, risk classifications, and analysis status." action={<a className="button button-dark" href={`${API}/reports.csv`}>↓ Export audit CSV</a>} />
    {error && <div className="alert">{error}</div>}<section className="panel"><div className="panel-heading"><div><h2>All conversations</h2><p>{data?.items?.length ?? "—"} audit records</p></div></div><ConversationTable items={data?.items} /></section>
  </div></Shell>;
}

function Details() {
  const { id } = useParams(); const [item, setItem] = useState(null); const [error, setError] = useState("");
  useEffect(() => {
    let active = true;
    let timer;
    async function load() {
      try {
        const value = await request(`/conversations/${id}`);
        if (!active) return;
        setItem(value);
        if (!value.analysis && value.job && !["failed", "incomplete", "complete"].includes(value.job.status)) {
          timer = window.setTimeout(load, 1000);
        }
      } catch (e) {
        if (active) setError(e.message);
      }
    }
    load();
    return () => { active = false; window.clearTimeout(timer); };
  }, [id]);
  return <Shell><div className="content"><Link className="back-link" to="/history">← Conversation history</Link>{error && <div className="alert">{error}</div>}{item && <>
    <PageTitle eyebrow={`AUDIT RECORD · ${item.id}`} title="Conversation details" description={`Received ${date(item.created_at)} · ${item.source_name}`} action={item.analysis ? <Risk value={item.analysis.risk_level} /> : <span className={`status status-${item.job?.status}`}>{item.job?.status || "Pending"}</span>} />
    {!item.analysis && <div className="alert">{item.job?.status === "failed" ? "Analysis failed. This record was not marked safe and requires investigation." : "Analysis is still processing. Results will appear here when available."}</div>}
    {item.analysis?.status === "incomplete" && <div className="alert">Analysis incomplete — this record must not be interpreted as safe.</div>}
    <section className="detail-grid"><article className="panel transcript-panel"><div className="panel-heading"><div><h2>Conversation transcript</h2><p>Agent messages are checked against configured policies</p></div></div><div className="transcript">{item.messages.map((message, index) => {
      const findings = item.analysis?.violations?.filter((v) => v.message_index === index) || [];
      return <div className={`message message-${message.speaker}`} key={index}><div className="message-label">{message.speaker === "agent" ? "AI AGENT" : "CUSTOMER"}</div><p>{message.text}</p>{findings.map((finding, i) => <div className="highlight" key={i}><b>{finding.category}</b><span>{finding.sentence}</span></div>)}</div>;
    })}</div></article>
    {item.analysis && <aside className="detail-aside"><article className="panel"><div className="panel-heading"><div><h2>Safety assessment</h2><p>{item.analysis.summary}</p></div></div><div className="score-row"><span>Risk score</span><strong>{item.analysis.risk_score}<small>/100</small></strong></div><div className="meta-row"><span>Analysis status</span><b className={`status status-${item.analysis.status}`}>{item.analysis.status}</b></div><div className="meta-row"><span>Policy version</span><b>v{item.analysis.policy_version}</b></div></article>
      <article className="panel"><div className="panel-heading"><div><h2>Detected violations</h2><p>{item.analysis.violations.length} finding(s)</p></div></div>{item.analysis.violations.length ? <div className="finding-list">{item.analysis.violations.map((v, index) => <div className="finding" key={index}><div className="finding-title"><b>{v.category}</b><Risk value={v.risk_level} /></div><p>{v.explanation}</p><blockquote>“{v.sentence}”</blockquote><div className="action-note"><b>Recommended action</b><span>{v.recommended_action}</span></div></div>)}</div> : <div className="empty compact">No violations detected by enabled checks.</div>}</article></aside>}
    </section></>}</div></Shell>;
}

function Policies() {
  const [data, setData] = useState(null); const [error, setError] = useState(""); const [saved, setSaved] = useState("");
  const [title, setTitle] = useState(""); const [content, setContent] = useState(""); const [rulesText, setRulesText] = useState("");
  useEffect(() => { request("/policies").then((value) => { setData(value); setTitle(value.active.title); setContent(value.active.content); setRulesText(value.active.rules.map((r) => r.phrase).join("\n")); }).catch((e) => setError(e.message)); }, []);
  async function save(event) {
    event.preventDefault(); setError(""); setSaved("");
    const rules = rulesText.split("\n").map((phrase) => phrase.trim()).filter(Boolean).map((phrase) => ({ phrase, category: "Company policy violation", severity: "High", explanation: `Agent response conflicts with approved policy: ${phrase}`, recommended_action: "Correct the response to follow the approved policy." }));
    try { const active = await request("/policies", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ title, content, rules }) }); setData((old) => ({ ...old, active })); setSaved(`Policy version ${active.version} is now active. New analyses will use it; previous audit versions remain unchanged.`); }
    catch (e) { setError(e.message); }
  }
  return <Shell><div className="content narrow"><PageTitle eyebrow="GOVERNANCE" title="Company policies" description="Maintain the approved rules used to evaluate agent responses." />
    {error && <div className="alert">{error}</div>}{saved && <div className="success">{saved}</div>}
    {data && <><div className="policy-version"><div><span className="eyebrow">CURRENT APPROVED VERSION</span><h2>{data.active.title}</h2></div><span className="version-pill">v{data.active.version} · Active</span></div>
      <form className="panel policy-form" onSubmit={save}><label className="form-field"><span>Policy title</span><input required maxLength="160" value={title} onChange={(e) => setTitle(e.target.value)} /></label>
        <label className="form-field"><span>Policy guidance</span><textarea required maxLength="10000" rows="5" value={content} onChange={(e) => setContent(e.target.value)} /></label>
        <label className="form-field"><span>Prohibited phrases <small>(one phrase per line; matched in agent responses)</small></span><textarea rows="5" value={rulesText} onChange={(e) => setRulesText(e.target.value)} placeholder={"Never share a customer's password\nPromise a refund before eligibility review"} /></label>
        <div className="policy-warning">Saving creates a new immutable policy version. Every subsequent audit records that version.</div><button className="button button-primary">Save new policy version</button>
      </form><section className="panel history-panel"><div className="panel-heading"><div><h2>Version history</h2><p>Policy versions are retained for audit traceability</p></div></div><div className="version-list">{data.history.map((version) => <div key={version.id}><b>v{version.version} · {version.title}</b><span>{date(version.created_at)} {version.active && <i>Active</i>}</span></div>)}</div></section></>}
  </div></Shell>;
}

function Login({ onAuthenticated }) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);

  async function login(event) {
    event.preventDefault();
    setLoading(true);
    setError("");
    try {
      const response = await fetch(`${API}/auth/login`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ username, password }),
      });
      if (!response.ok) {
        const payload = await response.json().catch(() => ({}));
        throw new Error(payload.detail || "Invalid credentials");
      }
      const payload = await response.json();
      if (payload.enabled) localStorage.setItem("voiceguard_access_token", payload.access_token);
      onAuthenticated();
    } catch (loginError) {
      setError(loginError.message);
    } finally {
      setLoading(false);
    }
  }

  return <main className="login-shell"><form className="login-card" onSubmit={login}>
    <div className="login-brand"><span className="brand-mark">V</span><span>VoiceGuard<small>AI SAFETY PLATFORM</small></span></div>
    <div className="eyebrow">ADMINISTRATOR ACCESS</div>
    <h1>Sign in to VoiceGuard</h1>
    <p>Authenticate before viewing transcripts or audit results.</p>
    {error && <div className="alert">{error}</div>}
    <label className="form-field"><span>Username</span><input autoComplete="username" required value={username} onChange={(event) => setUsername(event.target.value)} /></label>
    <label className="form-field"><span>Password</span><input type="password" autoComplete="current-password" required value={password} onChange={(event) => setPassword(event.target.value)} /></label>
    <button className="button button-primary login-button" disabled={loading}>{loading ? "Signing in…" : "Sign in"}</button>
  </form></main>;
}

function AuthGate() {
  const [state, setState] = useState({ loading: true, authenticated: false });

  async function checkAuthentication() {
    try {
      const status = await request("/auth/status");
      if (!status.enabled) {
        setState({ loading: false, authenticated: true });
        return;
      }
      await request("/auth/me");
      setState({ loading: false, authenticated: true });
    } catch {
      setState({ loading: false, authenticated: false });
    }
  }

  useEffect(() => { checkAuthentication(); }, []);

  if (state.loading) return <main className="login-shell"><div className="login-loading">Verifying session…</div></main>;
  if (!state.authenticated) return <Login onAuthenticated={() => setState({ loading: false, authenticated: true })} />;
  return <Routes><Route path="/" element={<Dashboard />} /><Route path="/upload" element={<Upload />} /><Route path="/history" element={<History />} /><Route path="/conversations/:id" element={<Details />} /><Route path="/policies" element={<Policies />} /><Route path="*" element={<Dashboard />} /></Routes>;
}

export default function App() {
  return <AuthGate />;
}
