import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState, type FormEvent, type ReactNode } from 'react'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router'
import { api, query, type Page } from '../lib/api'
import { useAuth, useMe } from '../lib/auth'
import { Composer, StatusBadge, Thread, statusLabel, useMessages, type ConversationStatus } from '../lib/chat'
import { formatDateTime, formatMoney, humanize, timeAgo } from '../lib/format'
import { Badge, Button, Dialog, Empty, ErrorNotice, Input, Loading, Notice, PageHeader, Panel, Select, Table, Textarea, useTitle, type Tone } from '../lib/ui'

type Escalation = {
  id: string; conversation_id: string; reason_code: string; priority: string; summary: string; status: string; created_at: string
  claimed_by: string | null; claimed_by_name: string | null; subject: string; customer_name: string; customer_tier: string
}
type Row = { id: string; subject: string; status: ConversationStatus; customer_name: string; customer_tier: string; assigned_to_name: string | null; last_message: string; last_message_at: string }
type Conversation = {
  id: string; subject: string; status: ConversationStatus; customer_id: string; customer_name: string; customer_tier: string; assigned_to: string | null
  assigned_to_name: string | null; summary: string | null; ai_working: boolean; rating: number | null; reopened_count: number; created_at: string
  escalation: Escalation | null
}
type Item = { id: string; name: string; quantity: number; unit_price_minor: number; refunded: boolean; final_sale: boolean }
type Order = { number: string; status: string; placed_on: string; estimated_delivery: string | null; delivered_on: string | null; items: Item[]; total_minor: number; refunded_minor: number; currency: string }
type Part<T> = { available: boolean; data: T | null }
type Context = {
  customer: { display_name: string; email: string; tier: string }
  profile: Part<{ phone: string | null; customer_since: string | null }>
  orders: Part<Order[]>
  subscription: Part<{ plan: string; status: string; renews_on: string | null; ends_on: string | null }>
  tickets: { id: string; number: number; subject: string; status: string }[]
}
type ToolCall = { tool_name: string; risk: string; arguments: Record<string, unknown>; permission_result: string; denial_reason: string | null; status: string; error_code: string | null; attempts: number; duration_ms: number | null; result: unknown }
type Turn = {
  id: string; status: string; confidence: string | null; confidence_signals: Record<string, unknown>; verification: Record<string, unknown>; correlation_id: string
  question: string; created_at: string; started_at: string | null; finished_at: string | null; tool_calls: ToolCall[]
  model_calls: { purpose: string; provider: string; model: string; input_tokens: number; output_tokens: number; latency_ms: number; estimated_cost_usd: number | null; error_code: string | null }[]
}

const reasons: Record<string, string> = {
  customer_requested: 'Asked for a person', safety_or_legal: 'Safety or legal', high_priority_complaint: 'Serious complaint', insufficient_evidence: 'No answer found',
  verification_failed: 'Answer failed checks', conflicting_policy: 'Policies disagree', restricted_request: 'Denied requests', repeated_failure: 'Technical problem', budget_exhausted: 'AI budget used up',
}
export const priorityTone = (p: string): Tone => (p === 'urgent' ? 'bad' : p === 'high' ? 'warn' : 'neutral')

export function InboxPage() {
  const [params, setParams] = useSearchParams()
  const me = useMe()
  const tab = params.get('view') ?? 'waiting'
  const tabs = [['waiting', 'Waiting'], ['mine', 'Mine'], ['all', 'All conversations']] as const
  return (
    <>
      <PageHeader title="Inbox" />
      <div className="mb-4 flex gap-1" role="tablist" aria-label="Inbox views">
        {tabs.map(([id, label]) => (
          <button key={id} type="button" role="tab" aria-selected={tab === id} onClick={() => setParams({ view: id })}
            className={`rounded-md px-3 py-1.5 ${tab === id ? 'bg-pine-soft font-medium text-pine' : 'hover:bg-slate-soft'}`}>{label}</button>
        ))}
      </div>
      {tab === 'waiting' ? <Queue /> : <ConversationList key={tab} fixed={tab === 'mine' ? { assigned_to: me.id, status: 'human_active' } : undefined} />}
    </>
  )
}

function Queue() {
  const cache = useQueryClient()
  const navigate = useNavigate()
  const [filters, setFilters] = useState({ priority: '', reason_code: '' })
  const queue = useQuery({ queryKey: ['escalations', filters], queryFn: () => api<{ items: Escalation[] }>(`/escalations${query(filters)}`), refetchInterval: 5000 })
  const claim = useMutation({
    mutationFn: (e: Escalation) => api(`/escalations/${e.id}/claim`, { method: 'POST' }),
    onSuccess: (_, e) => void navigate(`/inbox/${e.conversation_id}`),
    onSettled: () => cache.invalidateQueries({ queryKey: ['escalations'] }),
  })
  return (
    <Panel flush title="Waiting for a person" actions={<div className="flex gap-2">
      <Select label="Priority" hideLabel value={filters.priority} onChange={(e) => setFilters({ ...filters, priority: e.target.value })}><option value="">Priority: all</option>{['urgent', 'high', 'normal'].map((p) => <option key={p} value={p}>{humanize(p)}</option>)}</Select>
      <Select label="Reason" hideLabel value={filters.reason_code} onChange={(e) => setFilters({ ...filters, reason_code: e.target.value })}><option value="">Reason: all</option>{Object.entries(reasons).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</Select>
    </div>}>
      <ErrorNotice error={queue.error ?? claim.error} />
      {queue.isPending ? <Loading /> : !queue.data?.items.length ? <Empty title="Nobody is waiting">New requests appear here on their own.</Empty> : (
        <ul className="divide-y divide-line">
          {queue.data.items.map((e) => (
            <li key={e.id} className="flex flex-wrap items-start gap-3 px-4 py-3">
              <div className="min-w-0 flex-1 basis-80">
                <p className="flex flex-wrap items-center gap-2">
                  <Badge tone={priorityTone(e.priority)}>{humanize(e.priority)}</Badge>
                  <Link to={`/inbox/${e.conversation_id}`} className="font-medium hover:underline">{e.customer_name}</Link>
                  {e.customer_tier === 'priority' && <Badge tone="good">Priority customer</Badge>}
                  <span className="text-muted">{reasons[e.reason_code] ?? humanize(e.reason_code)}, {timeAgo(e.created_at)}</span>
                </p>
                <p className="mt-1 line-clamp-2 text-muted">{e.summary}</p>
              </div>
              <Button busy={claim.isPending && claim.variables?.id === e.id} onClick={() => claim.mutate(e)}>Take over</Button>
            </li>
          ))}
        </ul>
      )}
    </Panel>
  )
}

function ConversationList({ fixed }: { fixed?: Record<string, string> }) {
  const [filters, setFilters] = useState({ q: '', status: '', since: '', until: '' })
  const list = useInfiniteQuery({
    queryKey: ['conversations', fixed, filters],
    queryFn: ({ pageParam }) => api<Page<Row>>(`/conversations${query({ ...filters, since: filters.since && new Date(filters.since).toISOString(), until: filters.until && new Date(filters.until).toISOString(), ...fixed, cursor: pageParam })}`),
    initialPageParam: '', getNextPageParam: (l) => l.next_cursor, refetchInterval: 10_000,
  })
  const rows = list.data?.pages.flatMap((p) => p.items) ?? []
  const search = (e: FormEvent<HTMLFormElement>) => { e.preventDefault(); setFilters(Object.fromEntries(new FormData(e.currentTarget)) as typeof filters) }
  return (
    <Panel flush>
      {!fixed && (
        <form onSubmit={search} className="flex flex-wrap items-end gap-2 border-b border-line p-3">
          <div className="min-w-56 flex-1"><Input label="Search messages or customer" name="q" type="search" /></div>
          <Select label="Status" name="status"><option value="">All</option>{Object.entries(statusLabel).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</Select>
          <Input label="From" name="since" type="date" /><Input label="Until" name="until" type="date" />
          <Button type="submit" variant="secondary">Search</Button>
        </form>
      )}
      <ErrorNotice error={list.error} />
      {list.isPending ? <Loading /> : !rows.length ? <Empty title={fixed ? 'You have no open conversations' : 'No conversations found'}>{fixed && 'Take one from the waiting list.'}</Empty> : (
        <Table label="Conversations" head={['Customer', 'Conversation', 'Status', 'Handled by', 'Last message']}>
          {rows.map((c) => (
            <tr key={c.id}>
              <td className="whitespace-nowrap">{c.customer_name}</td>
              <td className="max-w-md"><Link to={`/inbox/${c.id}`} className="font-medium text-pine hover:underline">{c.subject}</Link><p className="truncate text-xs text-muted">{c.last_message}</p></td>
              <td><StatusBadge status={c.status} /></td><td>{c.assigned_to_name ?? '–'}</td><td className="whitespace-nowrap">{timeAgo(c.last_message_at)}</td>
            </tr>
          ))}
        </Table>
      )}
      {list.hasNextPage && <div className="border-t border-line p-3 text-center"><Button variant="quiet" onClick={() => void list.fetchNextPage()}>Load more</Button></div>}
    </Panel>
  )
}

export function WorkspacePage() {
  const { id = '' } = useParams()
  return <Workspace key={id} id={id} />
}

function Workspace({ id }: { id: string }) {
  useTitle('Conversation')
  const me = useMe()
  const { can } = useAuth()
  const cache = useQueryClient()
  const navigate = useNavigate()
  const [dialog, setDialog] = useState<'resolve' | 'assign' | 'refund' | null>(null)
  const [tab, setTab] = useState<'customer' | 'ai' | 'notes'>('customer')
  const conversation = useQuery({ queryKey: ['conversation', id], queryFn: () => api<Conversation>(`/conversations/${id}`) })
  const refresh = () => { for (const k of ['conversation', 'trace', 'notes', 'escalations', 'conversations', 'context']) void cache.invalidateQueries({ queryKey: [k] }) }
  const messages = useMessages(id, refresh)
  const act = useMutation({ mutationFn: ({ path, body }: { path: string; body?: unknown }) => api(path, { method: 'POST', body }), onSuccess: () => { setDialog(null); refresh() } })
  if (conversation.isPending || messages.isPending) return <Loading />
  if (conversation.error || messages.error) return <ErrorNotice error={conversation.error ?? messages.error} />
  const c = conversation.data
  const mine = c.status === 'human_active' && c.assigned_to === me.id
  const post = (path: string, body?: unknown) => act.mutate({ path: `/conversations/${id}/${path}`, body })
  const context = <CustomerContext id={c.customer_id} />
  return (
    <div className="-m-4 flex flex-col lg:-m-6 lg:h-dvh">
      <header className="flex flex-wrap items-center gap-x-3 gap-y-2 border-b border-line bg-panel px-4 py-2.5">
        <Link to="/inbox" className="text-pine hover:underline">Inbox</Link>
        <h1 className="min-w-0 flex-1 truncate font-semibold">{c.customer_name}: {c.subject}</h1>
        <StatusBadge status={c.status} />{c.assigned_to_name && <span className="text-muted">{c.assigned_to_name}</span>}
        {c.status === 'waiting_for_human' && c.escalation && <Button busy={act.isPending} onClick={() => act.mutate({ path: `/escalations/${c.escalation!.id}/claim` })}>Take over</Button>}
        {mine && <>
          <Button variant="quiet" onClick={() => post('release')}>Put back in queue</Button>
          <Button variant="secondary" onClick={() => post('return-to-ai')}>Return to AI</Button>
          <Button onClick={() => setDialog('resolve')}>Resolve</Button>
        </>}
        {can('work.assign') && !['resolved', 'closed'].includes(c.status) && <Button variant="quiet" onClick={() => setDialog('assign')}>Assign</Button>}
      </header>
      {!dialog && <ErrorNotice error={act.error} />}
      <div className="grid min-h-0 flex-1 lg:grid-cols-[1fr_24rem]">
        <section aria-label="Conversation" className="flex h-[70dvh] min-h-0 flex-col lg:h-auto">
          <Thread viewer="staff" messages={messages.data} stage={messages.stage} working={c.status === 'ai_active' && (c.ai_working || !!messages.stage)} />
          {mine ? <Composer conversationId={id} placeholder="Reply to the customer" onSent={(s) => { messages.add([s.message]); refresh() }} />
            : <p className="border-t border-line bg-panel p-3 text-center text-muted">{c.status === 'ai_active' ? 'The AI is answering this customer.' : c.status === 'waiting_for_human' ? 'Take over to reply.' : c.status === 'human_active' ? `${c.assigned_to_name} is handling this conversation.` : 'This conversation has ended.'}</p>}
        </section>
        <aside aria-label="Details" className="min-h-0 overflow-y-auto border-l border-line bg-panel">
          <div role="tablist" aria-label="Details" className="sticky top-0 flex gap-1 border-b border-line bg-panel px-3 py-2">
            {([['customer', 'Customer'], ['ai', 'AI activity'], ['notes', 'Notes']] as const).map(([k, label]) => (
              <button key={k} type="button" role="tab" aria-selected={tab === k} onClick={() => setTab(k)} className={`rounded-md px-2.5 py-1 ${tab === k ? 'bg-pine-soft font-medium text-pine' : 'hover:bg-slate-soft'}`}>{label}</button>
            ))}
          </div>
          <div className="space-y-5 p-4">
            {tab === 'customer' && <>
              {c.escalation && c.escalation.status !== 'resolved' && (
                <Section title="Why it was handed over"><p className="flex gap-2"><Badge tone={priorityTone(c.escalation.priority)}>{humanize(c.escalation.priority)}</Badge>{reasons[c.escalation.reason_code] ?? humanize(c.escalation.reason_code)}</p><p className="mt-1.5 text-muted">{c.escalation.summary}</p></Section>
              )}
              {c.summary && <Section title="AI summary"><p className="text-muted">{c.summary}</p></Section>}
              {context}
              {can('approvals.decide') && <Button variant="secondary" onClick={() => setDialog('refund')}>Request a refund</Button>}
            </>}
            {tab === 'ai' && <Trace id={id} />}
            {tab === 'notes' && <Notes id={id} />}
          </div>
        </aside>
      </div>
      <Dialog open={dialog === 'resolve'} title="Resolve conversation" onClose={() => setDialog(null)}>
        <form className="space-y-4" onSubmit={(e) => { e.preventDefault(); const f = new FormData(e.currentTarget); act.mutate({ path: `/conversations/${id}/resolve`, body: { note: f.get('note'), resolve_ticket: f.has('ticket') } }, { onSuccess: () => void navigate('/inbox?view=mine') }) }}>
          <ErrorNotice error={act.error} />
          <Textarea label="What solved it?" name="note" required maxLength={2000} hint="Only your team sees this note" />
          <label className="flex items-center gap-2"><input type="checkbox" name="ticket" defaultChecked /> Also resolve the linked ticket</label>
          <div className="flex justify-end"><Button type="submit" busy={act.isPending}>Resolve</Button></div>
        </form>
      </Dialog>
      <Dialog open={dialog === 'assign'} title="Assign conversation" onClose={() => setDialog(null)}>
        <AssignForm error={act.error} busy={act.isPending} onAssign={(user_id) => post('assign', { user_id })} />
      </Dialog>
      <Dialog open={dialog === 'refund'} title="Request a refund" onClose={() => setDialog(null)}>
        <RefundForm conversationId={id} customerId={c.customer_id} onDone={() => { setDialog(null); refresh() }} />
      </Dialog>
    </div>
  )
}

const Section = ({ title, children }: { title: string; children: ReactNode }) => <section><h2 className="mb-1.5 font-semibold">{title}</h2>{children}</section>

export type Member = { id: string; display_name: string; role: string }

function AssignForm({ error, busy, onAssign }: { error: unknown; busy: boolean; onAssign: (id: string) => void }) {
  const team = useQuery({ queryKey: ['team'], queryFn: () => api<{ items: Member[] }>('/team') })
  return (
    <form className="space-y-4" onSubmit={(e) => { e.preventDefault(); onAssign(String(new FormData(e.currentTarget).get('user'))) }}>
      <ErrorNotice error={error ?? team.error} />
      <p className="text-muted">The AI stops answering as soon as you assign a team member.</p>
      <Select label="Team member" name="user">{team.data?.items.map((m) => <option key={m.id} value={m.id}>{m.display_name} ({m.role})</option>)}</Select>
      <div className="flex justify-end"><Button type="submit" busy={busy}>Assign</Button></div>
    </form>
  )
}

const useContext = (id: string) => useQuery({ queryKey: ['context', id], queryFn: () => api<Context>(`/customers/${id}/context`), staleTime: 60_000 })
const down = <p className="text-amber-ink">This system isn’t responding. Try again shortly.</p>

function CustomerContext({ id }: { id: string }) {
  const { data, isPending, error } = useContext(id)
  if (isPending) return <Loading label="Loading customer data" />
  if (error) return <ErrorNotice error={error} />
  return (
    <>
      <Section title="Customer">
        <p>{data.customer.display_name} {data.customer.tier === 'priority' && <Badge tone="good">Priority</Badge>}</p>
        <p className="break-all text-muted">{data.customer.email}</p>
        {!data.profile.available ? down : data.profile.data ? <p className="text-muted">{data.profile.data.phone}{data.profile.data.customer_since && `, customer since ${data.profile.data.customer_since.slice(0, 4)}`}</p> : <p className="text-muted">Not found in the CRM</p>}
      </Section>
      <Section title="Orders">
        {!data.orders.available ? down : !data.orders.data?.length ? <p className="text-muted">No orders</p> : (
          <ul className="space-y-2.5">{data.orders.data.slice(0, 5).map((o) => (
            <li key={o.number}>
              <p className="flex justify-between gap-2"><span className="font-medium">{o.number}</span><span>{formatMoney(o.total_minor, o.currency)}</span></p>
              <p className="text-muted">{humanize(o.status)}{o.delivered_on ? ` ${o.delivered_on}` : o.estimated_delivery ? `, expected ${o.estimated_delivery}` : ''}{o.refunded_minor > 0 && `, refunded ${formatMoney(o.refunded_minor, o.currency)}`}</p>
              <p className="text-xs text-muted">{o.items.map((i) => `${i.quantity} × ${i.name}`).join(', ')}</p>
            </li>
          ))}</ul>
        )}
      </Section>
      <Section title="Membership">{!data.subscription.available ? down : <p className="text-muted">{data.subscription.data ? `${data.subscription.data.plan}, ${data.subscription.data.status}` : 'None'}</p>}</Section>
      <Section title="Tickets">{!data.tickets.length ? <p className="text-muted">None</p> : <ul>{data.tickets.map((t) => <li key={t.id}><Link to={`/tickets/${t.id}`} className="text-pine hover:underline">{t.number}: {t.subject}</Link> <span className="text-muted">{humanize(t.status)}</span></li>)}</ul>}</Section>
    </>
  )
}

function RefundForm({ conversationId, customerId, onDone }: { conversationId: string; customerId: string; onDone: () => void }) {
  const { data, isPending } = useContext(customerId)
  const [number, setNumber] = useState('')
  const [key] = useState(() => crypto.randomUUID())
  const send = useMutation({ mutationFn: (body: unknown) => api('/approvals', { method: 'POST', body, key }), onSuccess: onDone })
  if (isPending) return <Loading />
  const orders = data?.orders.data ?? []
  const order = orders.find((o) => o.number === number) ?? orders[0]
  if (!order) return <Notice tone="warn">{data?.orders.available ? 'This customer has no orders.' : 'The order system isn’t responding, so a refund can’t be requested now.'}</Notice>
  return (
    <form className="space-y-4" onSubmit={(e) => { e.preventDefault(); const f = new FormData(e.currentTarget); send.mutate({ conversation_id: conversationId, order_number: order.number, item_ids: f.getAll('item'), reason: f.get('reason'), note: f.get('note') }) }}>
      <ErrorNotice error={send.error} />
      <Select label="Order" value={order.number} onChange={(e) => setNumber(e.target.value)}>{orders.map((o) => <option key={o.number}>{o.number}</option>)}</Select>
      <fieldset key={order.number}><legend className="font-medium">Items</legend>
        {order.items.map((i) => <label key={i.id} className="mt-1 flex items-center gap-2"><input type="checkbox" name="item" value={i.id} disabled={i.refunded} />{i.quantity} × {i.name}, {formatMoney(i.unit_price_minor, order.currency)}{i.refunded && ' (refunded)'}{i.final_sale && ' (final sale)'}</label>)}
      </fieldset>
      <Select label="Reason" name="reason">{['faulty', 'wrong_item', 'lost', 'late', 'changed_mind', 'other'].map((r) => <option key={r} value={r}>{humanize(r)}</option>)}</Select>
      <Textarea label="Note for the approver" name="note" maxLength={500} />
      <p className="text-muted">The system calculates the amount. Someone other than you must approve it.</p>
      <div className="flex justify-end"><Button type="submit" busy={send.isPending}>Send for approval</Button></div>
    </form>
  )
}

function Notes({ id }: { id: string }) {
  const cache = useQueryClient()
  const notes = useQuery({ queryKey: ['notes', id], queryFn: () => api<{ items: { id: string; content: string; author_name: string; created_at: string }[] }>(`/conversations/${id}/notes`) })
  const add = useMutation({ mutationFn: (content: string) => api(`/conversations/${id}/notes`, { method: 'POST', body: { content } }), onSuccess: () => cache.invalidateQueries({ queryKey: ['notes', id] }) })
  return (
    <>
      <p className="text-muted">Customers and the AI never see notes.</p>
      {notes.data?.items.map((n) => <article key={n.id} className="rounded-md bg-amber-soft px-3 py-2"><p className="whitespace-pre-line">{n.content}</p><p className="mt-1 text-xs text-amber-ink">{n.author_name}, {formatDateTime(n.created_at)}</p></article>)}
      <form className="space-y-2" onSubmit={(e) => { e.preventDefault(); const form = e.currentTarget; add.mutate(String(new FormData(form).get('note')), { onSuccess: () => form.reset() }) }}>
        <ErrorNotice error={notes.error ?? add.error} />
        <Textarea label="New note" name="note" required maxLength={4000} /><Button type="submit" variant="secondary" busy={add.isPending}>Add note</Button>
      </form>
    </>
  )
}

const callTone = (s: string): Tone => (s === 'succeeded' ? 'good' : s === 'denied' || s === 'failed' ? 'bad' : 'warn')

function Trace({ id }: { id: string }) {
  const trace = useQuery({ queryKey: ['trace', id], queryFn: () => api<{ turns: Turn[] }>(`/conversations/${id}/trace`) })
  if (trace.isPending) return <Loading />
  if (trace.error) return <ErrorNotice error={trace.error} />
  if (!trace.data.turns.length) return <Empty title="The AI has not answered here" />
  return (
    <ol className="space-y-4">
      {[...trace.data.turns].reverse().map((t) => {
        const cost = t.model_calls.reduce((n, m) => n + Number(m.estimated_cost_usd ?? 0), 0)
        const checks = t.verification.code_checks
        return (
          <li key={t.id} className="border-b border-line pb-4">
            <p className="font-medium">“{t.question}”</p>
            <p className="mt-1 flex flex-wrap gap-1.5"><Badge tone={t.status === 'answered' ? 'good' : 'warn'}>{humanize(t.status)}</Badge>{t.confidence && <Badge>{humanize(t.confidence)} confidence</Badge>}{!!t.confidence_signals.possible_injection && <Badge tone="bad">Possible manipulation</Badge>}</p>
            {Array.isArray(checks) && checks.length > 0 && <ul className="mt-1.5 list-disc pl-5 text-brick">{checks.map((x) => <li key={String(x)}>{String(x)}</li>)}</ul>}
            {t.tool_calls.map((x, i) => (
              <details key={i} className="mt-2 rounded-md border border-line">
                <summary className="flex cursor-pointer items-center justify-between gap-2 px-2.5 py-1.5"><span>{humanize(x.tool_name)}</span><Badge tone={callTone(x.status)}>{x.denial_reason ? `Denied: ${humanize(x.denial_reason).toLowerCase()}` : humanize(x.status)}</Badge></summary>
                <pre className="max-h-60 overflow-auto border-t border-line p-2.5 text-xs whitespace-pre-wrap break-words">{JSON.stringify({ arguments: x.arguments, result: x.result, error: x.error_code, attempts: x.attempts, duration_ms: x.duration_ms }, null, 1)}</pre>
              </details>
            ))}
            <p className="mt-2 text-xs text-muted">{t.model_calls.length} model calls ({t.model_calls[0]?.provider === 'mock' ? 'simulated model' : t.model_calls[0]?.model ?? 'none'}), {t.model_calls.reduce((n, m) => n + m.input_tokens + m.output_tokens, 0)} tokens{cost > 0 && `, about $${cost.toFixed(4)}`}</p>
            <p className="font-mono text-[0.6875rem] break-all text-muted">Trace {t.correlation_id}</p>
          </li>
        )
      })}
    </ol>
  )
}
