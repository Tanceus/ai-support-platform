import { useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { Link, useSearchParams } from 'react-router'
import { api, query, rawRequest } from '../lib/api'
import { useAuth, useMe } from '../lib/auth'
import { humanize } from '../lib/format'
import { Badge, Button, Empty, ErrorNotice, Input, Loading, Notice, PageHeader, Panel, Select, Table, type Tone } from '../lib/ui'

type Metric = { key: string; label: string; value: number | null; unit: 'count' | 'ratio' | 'seconds' | 'usd'; kind: 'measured' | 'estimated' | 'simulated'; sample_size: number; note: string }
type Day = { day: string; started: number; escalated: number }
type Report = {
  metrics: Metric[]; daily?: Day[]; reasons?: { name: string; count: number }[]; workload?: { name: string; active: number; resolved: number }[]
  simulated_model?: boolean; confidence?: { name: string; count: number }[]
  tools?: { name: string; calls: number; succeeded: number; failed: number; denied: number; p95_ms: number | null }[]
}

const number = new Intl.NumberFormat()
export function formatMetric(m: Pick<Metric, 'value' | 'unit'>): string {
  if (m.value === null) return 'No data'
  if (m.unit === 'ratio') return `${(m.value * 100).toFixed(m.value === 0 || m.value === 1 ? 0 : 1)}%`
  if (m.unit === 'usd') return m.value > 0 && m.value < 0.1 ? `$${m.value.toFixed(4)}` : `$${m.value.toFixed(2)}`
  if (m.unit === 'count') return number.format(m.value)
  if (m.value < 90) return `${m.value.toFixed(1)} s`
  return m.value < 5400 ? `${Math.round(m.value / 60)} min` : `${(m.value / 3600).toFixed(1)} h`
}
const kindTone: Record<Metric['kind'], Tone> = { measured: 'good', estimated: 'warn', simulated: 'neutral' }

export function Metrics({ items }: { items: Metric[] }) {
  return (
    <dl className="grid grid-cols-[repeat(auto-fill,minmax(13rem,1fr))] gap-px overflow-hidden rounded-lg border border-line bg-panel">
      {items.map((m) => (
        <div key={m.key} className="flex flex-col p-4 outline outline-1 outline-line">
          <dt className="text-muted">{m.label}</dt>
          <dd className={`mt-1 text-2xl font-semibold tracking-tight ${m.value === null ? 'text-muted' : ''}`}>{formatMetric(m)}</dd>
          <dd className="mt-2 flex items-center gap-2 text-xs text-muted"><Badge tone={kindTone[m.kind]}>{humanize(m.kind)}</Badge>{m.unit !== 'count' && `from ${number.format(m.sample_size)}`}</dd>
          {m.note && <dd className="mt-1.5 text-xs text-muted">{m.note}</dd>}
        </div>
      ))}
    </dl>
  )
}

const HANDLED = '#1f8a68'
const HANDED = '#c2620a'

export function DailyChart({ days }: { days: Day[] }) {
  const [hover, setHover] = useState<number | null>(null)
  const [table, setTable] = useState(false)
  const most = Math.max(...days.map((d) => d.started), 0)
  const step = Math.max(1, Math.ceil(most / 4))
  const top = step * 4
  const W = 720, H = 200, left = 32, bottom = 22, height = H - bottom - 8
  const slot = (W - left) / days.length
  const bar = Math.min(24, Math.max(2, slot - 2))
  const y = (v: number) => 8 + height - (v / top) * height
  const label = (d: string) => new Date(`${d}T00:00`).toLocaleDateString(undefined, { month: 'short', day: 'numeric' })
  const every = Math.ceil(days.length / 7)
  const active = hover === null ? undefined : days[hover]
  return (
    <Panel title="Conversations started per day" actions={<Button variant="quiet" onClick={() => setTable(!table)}>{table ? 'Show chart' : 'Show table'}</Button>}>
      {table ? (
        <div className="max-h-72 overflow-y-auto"><Table label="Conversations per day" head={['Day', 'Started', 'Handed over']}>
          {days.map((d) => <tr key={d.day}><td>{label(d.day)}</td><td>{d.started}</td><td>{d.escalated}</td></tr>)}
        </Table></div>
      ) : !most ? <Empty title="No conversations in this period" /> : <>
        <div className="mb-2 flex min-h-5 flex-wrap items-center gap-x-4 text-xs">
          {([[HANDLED, 'Stayed with the AI'], [HANDED, 'Handed over to a person']] as const).map(([c, t]) => <span key={t} className="flex items-center gap-1.5"><span aria-hidden className="size-2.5 rounded-sm" style={{ background: c }} />{t}</span>)}
          <span className="ml-auto text-muted" aria-live="polite">{active && `${label(active.day)}: ${active.started} started, ${active.escalated} handed over`}</span>
        </div>
        <svg viewBox={`0 0 ${W} ${H}`} className="w-full" role="img" aria-label="Column chart of conversations per day. The table view has the same numbers." onMouseLeave={() => setHover(null)}>
          {[0, 1, 2, 3, 4].map((i) => <g key={i}><line x1={left} x2={W} y1={y(i * step)} y2={y(i * step)} stroke="var(--color-line)" /><text x={left - 6} y={y(i * step) + 4} textAnchor="end" fontSize="11" fill="var(--color-muted)">{i * step}</text></g>)}
          {days.map((d, i) => {
            const x = left + i * slot + (slot - bar) / 2
            const kept = d.started - d.escalated
            const gap = kept && d.escalated ? 2 : 0
            return (
              <g key={d.day} opacity={hover === null || hover === i ? 1 : 0.45}>
                {kept > 0 && <Column x={x} y={y(kept)} width={bar} height={y(0) - y(kept)} fill={HANDLED} round={!d.escalated} />}
                {d.escalated > 0 && <Column x={x} y={y(d.started)} width={bar} height={y(kept) - y(d.started) - gap} fill={HANDED} round />}
                {i % every === 0 && <text x={left + (i + 0.5) * slot} y={H - 5} textAnchor="middle" fontSize="11" fill="var(--color-muted)">{label(d.day)}</text>}
                <rect x={left + i * slot} y={0} width={slot} height={H - bottom} fill="transparent" onMouseEnter={() => setHover(i)} />
              </g>
            )
          })}
        </svg>
      </>}
    </Panel>
  )
}

function Column({ x, y, width, height, fill, round }: { x: number; y: number; width: number; height: number; fill: string; round: boolean }) {
  const r = round ? Math.min(4, width / 2, height) : 0
  return <path fill={fill} d={`M${x},${y + height}V${y + r}q0,${-r} ${r},${-r}H${x + width - r}q${r},0 ${r},${r}V${y + height}Z`} />
}

const Counts = ({ title, head, rows }: { title: string; head: string; rows: { name: string; count: number }[] }) => {
  const most = Math.max(...rows.map((r) => r.count), 1)
  return (
    <Panel title={title}>
      {!rows.length ? <Empty title="No data in this period" /> : (
        <table className="w-full"><caption className="sr-only">{title}</caption><thead className="sr-only"><tr><th>{head}</th><th>Count</th></tr></thead>
          <tbody>{rows.map((r) => (
            <tr key={r.name}><th scope="row" className="w-2/5 py-1.5 pr-3 text-left font-normal">{humanize(r.name)}</th>
              <td><span className="flex items-center gap-2"><span aria-hidden className="h-3 rounded-r" style={{ width: `${(r.count / most) * 85}%`, background: HANDLED }} />{r.count}</span></td></tr>
          ))}</tbody></table>
      )}
    </Panel>
  )
}

const isoDay = (daysAgo: number) => new Date(Date.now() - daysAgo * 86_400_000).toISOString().slice(0, 10)
const tabs = [['business', 'Business'], ['operations', 'Operations'], ['ai', 'AI'], ['evaluations', 'Evaluation']] as const

export function AnalyticsPage() {
  const [params, setParams] = useSearchParams()
  const report = params.get('report') ?? 'business'
  const [filters, setFilters] = useState({ from: isoDay(29), to: isoDay(0), workspace_id: '', origin: 'live' })
  const [failure, setFailure] = useState<unknown>(null)
  const workspaces = useQuery({ queryKey: ['workspaces'], queryFn: () => api<{ items: { id: string; name: string }[] }>('/workspaces') })
  const set = (change: Partial<typeof filters>) => setFilters({ ...filters, ...change })
  const download = async () => {
    setFailure(null)
    try {
      const response = await rawRequest(`/analytics/export${query({ ...filters, report })}`)
      const url = URL.createObjectURL(await response.blob())
      const link = Object.assign(document.createElement('a'), { href: url, download: `${report}-${filters.from}-${filters.to}.csv` })
      link.click()
      URL.revokeObjectURL(url)
    } catch (e) { setFailure(e) }
  }
  return (
    <>
      <PageHeader title="Analytics" actions={report !== 'evaluations' && <Button variant="secondary" onClick={() => void download()}>Export CSV</Button>} />
      <div role="tablist" aria-label="Reports" className="mb-4 flex flex-wrap gap-1">
        {tabs.map(([k, t]) => <button key={k} type="button" role="tab" aria-selected={report === k} onClick={() => setParams({ report: k })} className={`rounded-md px-3 py-1.5 ${report === k ? 'bg-pine-soft font-medium text-pine' : 'hover:bg-slate-soft'}`}>{t}</button>)}
      </div>
      <ErrorNotice error={failure} />
      {report === 'evaluations' ? <Evaluations /> : <>
        <div className="mb-4 flex flex-wrap items-end gap-3">
          <Input label="From" type="date" value={filters.from} max={filters.to} onChange={(e) => e.target.value && set({ from: e.target.value })} />
          <Input label="To" type="date" value={filters.to} min={filters.from} onChange={(e) => e.target.value && set({ to: e.target.value })} />
          <Select label="Workspace" value={filters.workspace_id} onChange={(e) => set({ workspace_id: e.target.value })}><option value="">All</option>{workspaces.data?.items.map((w) => <option key={w.id} value={w.id}>{w.name}</option>)}</Select>
          <Select label="Data" value={filters.origin} onChange={(e) => set({ origin: e.target.value })}><option value="live">Real conversations</option><option value="seed">Sample conversations</option></Select>
        </div>
        <ReportView report={report} filters={filters} />
      </>}
    </>
  )
}

const useReport = (report: string, filters: Record<string, string>) =>
  useQuery({ queryKey: ['analytics', report, filters], queryFn: () => api<Report>(`/analytics/${report}${query(filters)}`), placeholderData: (old) => old })

function ReportView({ report, filters }: { report: string; filters: Record<string, string> }) {
  const { data, error, isPending } = useReport(report, filters)
  if (isPending) return <Loading />
  if (error) return <ErrorNotice error={error} />
  return (
    <div className="space-y-4">
      {filters.origin === 'seed' && <Notice tone="warn">These are sample conversations made for the demo. They say nothing about real customers.</Notice>}
      {data.simulated_model && <Notice tone="warn">These answers came from the simulated model, so AI quality figures don’t describe a real one.</Notice>}
      <Metrics items={data.metrics} />
      {data.daily && <DailyChart days={data.daily} />}
      <div className="grid items-start gap-4 xl:grid-cols-2">
        {data.reasons && <Counts title="Why conversations were handed over" head="Reason" rows={data.reasons} />}
        {data.confidence && <Counts title="Confidence of answers" head="Confidence" rows={data.confidence} />}
        {data.workload && <Panel flush title="Team workload">{!data.workload.length ? <Empty title="No assigned conversations" /> : <Table label="Workload" head={['Name', 'Open now', 'Resolved']}>{data.workload.map((w) => <tr key={w.name}><td>{w.name}</td><td>{w.active}</td><td>{w.resolved}</td></tr>)}</Table>}</Panel>}
      </div>
      {data.tools && <Panel flush title="Tools">{!data.tools.length ? <Empty title="No tool calls" /> : <Table label="Tools" head={['Tool', 'Calls', 'Succeeded', 'Failed', 'Denied', '95th percentile']}>{data.tools.map((t) => <tr key={t.name}><td>{humanize(t.name)}</td><td>{t.calls}</td><td>{t.succeeded}</td><td>{t.failed}</td><td>{t.denied}</td><td>{t.p95_ms === null ? '–' : `${Math.round(t.p95_ms)} ms`}</td></tr>)}</Table>}</Panel>}
    </div>
  )
}

type Evaluation = {
  rag?: { provider: string; model: string; cases: number; date: string; limitations: string[]; summary: { name: string; value: number | null; unit: Metric['unit']; sample_size: number }[]; categories: { name: string; cases: number; passed: number }[] }
  retrieval?: { questions: number; chunks: number; stages: Record<string, { recall_at_1: number; recall_at_3: number; recall_at_6: number; mrr: number }> }
}

function Evaluations() {
  const { data, error, isPending } = useQuery({ queryKey: ['evaluations'], queryFn: () => api<Evaluation>('/analytics/evaluations') })
  if (isPending) return <Loading />
  if (error) return <ErrorNotice error={error} />
  const { rag, retrieval } = data
  if (!rag && !retrieval) return <Empty title="No evaluation has been published" />
  return (
    <div className="space-y-4">
      <p className="max-w-2xl text-muted">Test results against labelled questions, measured before release. They are the same for every organization.</p>
      {rag && <>
        {rag.provider === 'mock' && <Notice tone="warn">This run used the simulated model. It tests the platform around the model, not a real model’s answers.</Notice>}
        <Panel flush title={`Answers and actions, ${rag.cases} cases`}>
          <Table label="Evaluation results" head={['Measure', 'Result', 'Cases']}>{rag.summary.map((m) => <tr key={m.name}><td>{m.name}</td><td>{formatMetric(m)}</td><td>{m.sample_size}</td></tr>)}</Table>
        </Panel>
        <Panel flush title="By category"><Table label="Results by category" head={['Category', 'Passed', 'Cases']}>{rag.categories.map((c) => <tr key={c.name}><td>{humanize(c.name)}</td><td>{c.passed}</td><td>{c.cases}</td></tr>)}</Table></Panel>
        <Panel title="Limits of this evaluation"><ul className="list-disc space-y-1 pl-5">{rag.limitations.map((l) => <li key={l}>{l}</li>)}</ul></Panel>
      </>}
      {retrieval && <Panel flush title={`Search, ${retrieval.questions} questions over ${retrieval.chunks} passages`}>
        <Table label="Search results" head={['Method', 'Right passage first', 'In the first 3', 'In the first 6', 'Mean reciprocal rank']}>
          {Object.entries(retrieval.stages).map(([k, s]) => <tr key={k}><td>{humanize(k)}</td>{[s.recall_at_1, s.recall_at_3, s.recall_at_6].map((v, i) => <td key={i}>{formatMetric({ value: v, unit: 'ratio' })}</td>)}<td>{s.mrr.toFixed(2)}</td></tr>)}
        </Table>
      </Panel>}
    </div>
  )
}

const links = [
  ['/inbox', 'conversations.handle', 'Inbox', 'Conversations that need a person'],
  ['/approvals', 'approvals.decide', 'Refund approvals', 'Requests waiting for a decision'],
  ['/tickets', 'tickets.manage', 'Tickets', 'Follow-up work'],
  ['/knowledge', 'knowledge.view', 'Knowledge base', 'What the AI may use to answer'],
] as const

export function DashboardPage() {
  const me = useMe()
  const { can } = useAuth()
  const allowed = can('analytics.view')
  const queue = useQuery({ queryKey: ['escalations', 'home'], queryFn: () => api<{ items: { id: string; priority: string }[] }>('/escalations'), refetchInterval: 10_000 })
  const waiting = queue.data?.items.length ?? 0
  const urgent = queue.data?.items.filter((e) => e.priority !== 'normal').length ?? 0
  return (
    <>
      <PageHeader title={`Welcome, ${me.display_name}`} />
      <div className="space-y-4">
        <ErrorNotice error={queue.error} />
        {queue.data && <Notice tone={waiting ? 'warn' : 'good'}>{waiting ? <>{waiting === 1 ? '1 customer is' : `${waiting} customers are`} waiting for a person{urgent > 0 && `, ${urgent} with raised priority`}. <Link to="/inbox" className="font-medium underline underline-offset-2">Open the inbox</Link></> : 'Nobody is waiting for a person.'}</Notice>}
        {allowed ? <Overview /> : (
          <ul className="grid gap-3 sm:grid-cols-2">{links.filter(([, p]) => can(p)).map(([to, , title, text]) => <li key={to}><Link to={to} className="block rounded-lg border border-line bg-panel p-4 hover:border-pine"><span className="font-semibold text-pine">{title}</span><span className="mt-0.5 block text-muted">{text}</span></Link></li>)}</ul>
        )}
      </div>
    </>
  )
}

function Overview() {
  const [origin, setOrigin] = useState('live')
  const filters = { from: isoDay(29), to: isoDay(0), workspace_id: '', origin }
  const business = useReport('business', filters)
  const operations = useReport('operations', filters)
  if (business.isPending || operations.isPending) return <Loading />
  if (business.error || operations.error) return <ErrorNotice error={business.error ?? operations.error} />
  const pick = (metrics: Metric[], ...keys: string[]) => metrics.filter((m) => keys.includes(m.key))
  return (
    <>
      <div className="flex flex-wrap items-center justify-between gap-2"><h2 className="font-semibold">Last 30 days</h2>
        <Select label="Data" hideLabel value={origin} onChange={(e) => setOrigin(e.target.value)}><option value="live">Real conversations</option><option value="seed">Sample conversations</option></Select></div>
      <Metrics items={[...pick(operations.data.metrics, 'conversations_started', 'ai_response_p50'), ...pick(business.data.metrics, 'resolution_rate', 'automation_rate', 'escalation_rate', 'csat')]} />
      <DailyChart days={operations.data.daily ?? []} />
      <Link to="/analytics" className="text-pine underline underline-offset-2">All reports</Link>
    </>
  )
}
