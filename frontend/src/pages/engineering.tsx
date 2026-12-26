import { ArrowRight, ArrowUpRight, Braces, Database, GitBranch, Layers2, Radar, Radio, Route, ShieldCheck, Timer, Zap } from 'lucide-react'

const repo = 'https://github.com/YashasviJadav03/tomato-live'
const baseline = repo + '/blob/5c8b381b02b27fa82e4333395c8a320ece62464b/'
const metrics = [
  ['Orders created in 120 s', '300'], ['Moving riders', '100'], ['Delivered during arrival', '238'],
  ['Delivered after drain', '300'], ['Observed invariant violations', '0'], ['Accepted GPS updates / s', '17.81'],
  ['READY → persisted offer p99', '417 ms'], ['Rider observation p99', '9.30 s'],
  ['READY → assignment p99', '9.95 s'], ['Compatible batch distance saved', '65.57% est.'],
]
const capabilities = [
  [ShieldCheck, 'Transactional dispatch', 'The READY transition enqueues a job in its order transaction. Offer acceptance takes consistent locks and enforces active capacity in PostgreSQL.'],
  [Timer, 'Durable queue', 'Independent workers claim leases with SKIP LOCKED. Expired leases and timed-out offers can be recovered by another worker.'],
  [Database, 'PostGIS eligibility', 'Indexed radius queries identify nearby riders. Stale GPS is excluded before candidate selection.'],
  [Radio, 'Realtime delivery', 'A transactional outbox publishes Redis notifications. Authenticated SSE replays durable events and reconciles the current order snapshot.'],
  [Braces, 'Payment verification', 'The webhook authenticates the exact body and timestamp, rejects replays, and applies verified payment state transactionally.'],
  [Route, 'Route batching', 'A two-order planner evaluates pickup precedence, estimated distance and added delay before suggesting a compatible route.'],
  [Radar, 'Surge-aware search', 'Nearby paid READY demand and available slots influence search radius and retry timing.'],
  [Zap, 'Distributed quotas', 'Redis token buckets share limits across instances and expose Retry-After on rejected requests.'],
  [Layers2, 'Grounded support', 'Authorized read-only tools use current order evidence and server ETA. Deterministic support remains available during provider failure.'],
] as const

export function Engineering() {
  return <div className="page engineering"><div className="page-heading"><div><span className="eyebrow"><GitBranch size={15} /> ENGINEERING</span><h1>Under the hood</h1>
    <p>Architecture and verified local workload results.</p></div><a className="button" href={repo} target="_blank" rel="noreferrer">GitHub <ArrowUpRight size={16} /></a></div>
  <section className="panel"><div className="panel-head"><div><h2>Runtime architecture</h2><p>Tomato Live request, dispatch and tracking paths</p></div></div>
    <div className="architecture-flow" role="img" aria-label="Browser connects to Caddy and FastAPI. FastAPI writes PostgreSQL, the worker claims jobs in PostgreSQL, and the publisher sends updates via Redis and SSE.">
      <span>Browser · Caddy</span><ArrowRight /><span>FastAPI</span><ArrowRight /><span>PostgreSQL · PostGIS</span><ArrowRight /><span>Dispatch worker</span>
      <div>Outbox publisher → Redis notifications → Authenticated SSE → Browser</div></div>
  </section>
  <section className="panel"><div className="panel-head"><div><h2>Benchmark results</h2><p>Phase 8 local evaluator workload · 120-second arrival window</p></div><span className="chip">MEASURED LOCALLY</span></div>
    <dl className="benchmark-grid">{metrics.map(([key, value]) => <div key={key}><dt>{key}</dt><dd>{value}</dd></div>)}</dl>
    <div className="audit-link"><a className="text-link" href={baseline + 'docs/PERFORMANCE.md#phase-8-mixed-workloads'} target="_blank" rel="noreferrer">Verified benchmark report <ArrowUpRight size={15} /></a></div>
  </section>
  <div className="capability-grid">{capabilities.map(([Icon, name, description]) => <section className="panel capability" key={name}><Icon size={19} /><h3>{name}</h3><p>{description}</p></section>)}</div>
  <div className="resource-links"><a className="button" href="/docs">Swagger API <ArrowUpRight size={15} /></a><a className="button" href={repo + '/blob/main/ARCHITECTURE.md'} target="_blank" rel="noreferrer">Architecture documentation <ArrowUpRight size={15} /></a></div>
  </div>
}
