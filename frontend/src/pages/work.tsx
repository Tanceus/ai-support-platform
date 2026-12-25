import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { Link, useParams } from 'react-router'
import { api, query, type Page } from '../lib/api'
import { useAuth, useMe } from '../lib/auth'
import { formatDateTime, formatMoney, humanize, timeAgo } from '../lib/format'
import { Badge, Button, Dialog, Empty, ErrorNotice, Input, Loading, Notice, PageHeader, Panel, Select, Table, Textarea, type Tone } from '../lib/ui'
import { priorityTone, type Member } from './desk'

type Approval = {
  id: string; conversation_id: string; order_number: string; amount_minor: number; currency: string; status: string; created_at: string; expires_at: string
  requested_by: string | null; requested_by_name: string | null; decided_by_name: string | null; decision_reason: string | null; customer_name: string
  external_ref: string | null; failure_code: string | null
  payload: { items: string[]; reason: string; note: string; evidence: { title: string; excerpt: string }[] }
}
type OrderView = { status: string; total: string; refunded: string; delivered_on: string | null; items: { id: string; name: string; quantity: number; price: string; refunded: boolean; final_sale: boolean }[] }

const approvalTone = (s: string): Tone => (s === 'executed' ? 'good' : s === 'pending' ? 'warn' : s === 'failed' ? 'bad' : 'neutral')

export function ApprovalsPage() {
  const [status, setStatus] = useState('pending')
  const [open, setOpen] = useState<string | null>(null)
  const list = useInfiniteQuery({
    queryKey: ['approvals', status], queryFn: ({ pageParam }) => api<Page<Approval>>(`/approvals${query({ status, cursor: pageParam })}`),
    initialPageParam: '', getNextPageParam: (l) => l.next_cursor, refetchInterval: 5000,
  })
  const rows = list.data?.pages.flatMap((p) => p.items) ?? []
  return (
    <>
      <PageHeader title="Refund approvals" description="No refund is issued until someone approves it here." />
      <Panel flush title="Requests" actions={<Select label="Status" hideLabel value={status} onChange={(e) => setStatus(e.target.value)}><option value="">All</option>{['pending', 'approved', 'executing', 'executed', 'failed', 'rejected', 'expired'].map((s) => <option key={s} value={s}>{humanize(s)}</option>)}</Select>}>
        <ErrorNotice error={list.error} />
        {list.isPending ? <Loading /> : !rows.length ? <Empty title={status === 'pending' ? 'Nothing to review' : 'No requests'} /> : (
          <Table label="Refund requests" head={['Order', 'Customer', 'Amount', 'Reason', 'Requested by', 'Status', '']}>
            {rows.map((a) => (
              <tr key={a.id}>
                <td className="font-medium whitespace-nowrap">{a.order_number}</td><td>{a.customer_name}</td><td className="whitespace-nowrap tabular-nums">{formatMoney(a.amount_minor, a.currency)}</td>
                <td>{humanize(a.payload.reason)}</td><td>{a.requested_by_name ?? 'AI assistant'}<p className="text-xs text-muted">{timeAgo(a.created_at)}</p></td>
                <td><Badge tone={approvalTone(a.status)}>{humanize(a.status)}</Badge>{a.failure_code && <p className="text-xs text-brick">{humanize(a.failure_code)}</p>}</td>
                <td><Button variant="secondary" onClick={() => setOpen(a.id)}>{a.status === 'pending' ? 'Review' : 'View'}</Button></td>
              </tr>
            ))}
          </Table>
        )}
        {list.hasNextPage && <div className="border-t border-line p-3 text-center"><Button variant="quiet" onClick={() => void list.fetchNextPage()}>Load more</Button></div>}
      </Panel>
      <Dialog open={!!open} title="Refund request" onClose={() => setOpen(null)}>{open && <Review id={open} limit={(list.data?.pages[0] as { agent_limit_minor?: number })?.agent_limit_minor ?? 0} onDone={() => setOpen(null)} />}</Dialog>
    </>
  )
}

function Review({ id, limit, onDone }: { id: string; limit: number; onDone: () => void }) {
  const { can } = useAuth()
  const me = useMe()
  const cache = useQueryClient()
  const [reason, setReason] = useState('')
  const approval = useQuery({ queryKey: ['approval', id], queryFn: () => api<Approval & { order: { available: boolean; data: OrderView | null } }>(`/approvals/${id}`) })
  const act = useMutation({ mutationFn: ({ path, body }: { path: string; body?: unknown }) => api(`/approvals/${id}/${path}`, { method: 'POST', body }), onSuccess: onDone, onSettled: () => { void cache.invalidateQueries({ queryKey: ['approvals'] }); void cache.invalidateQueries({ queryKey: ['approval', id] }) } })
  if (approval.isPending) return <Loading />
  if (approval.error) return <ErrorNotice error={approval.error} />
  const a = approval.data
  const above = !can('approvals.decide_any') && a.amount_minor > limit
  const own = a.requested_by === me.id
  return (
    <div className="space-y-4">
      <ErrorNotice error={act.error} />
      <p className="text-2xl font-semibold tabular-nums">{formatMoney(a.amount_minor, a.currency)}</p>
      <dl className="grid grid-cols-[8rem_1fr] gap-y-1.5">
        <dt className="text-muted">Order</dt><dd>{a.order_number}</dd>
        <dt className="text-muted">Items</dt><dd>{a.payload.items.join(', ')}</dd>
        <dt className="text-muted">Reason</dt><dd>{humanize(a.payload.reason)}{a.payload.note && `: ${a.payload.note}`}</dd>
        <dt className="text-muted">Requested by</dt><dd>{a.requested_by_name ?? 'AI assistant'}, for {a.customer_name}</dd>
        <dt className="text-muted">Order now</dt><dd>{!a.order.available ? <span className="text-amber-ink">The order system isn’t responding</span> : a.order.data ? `${humanize(a.order.data.status)}${a.order.data.delivered_on ? ` on ${a.order.data.delivered_on}` : ''}. Total ${a.order.data.total}, refunded ${a.order.data.refunded}.` : 'Not found'}</dd>
        {a.decided_by_name && <><dt className="text-muted">Decided by</dt><dd>{a.decided_by_name}{a.decision_reason && `: ${a.decision_reason}`}</dd></>}
        {a.external_ref && <><dt className="text-muted">Reference</dt><dd>{a.external_ref}</dd></>}
      </dl>
      {a.payload.evidence.map((e) => <blockquote key={e.excerpt} className="border-l-2 border-pine/40 pl-3 text-xs"><p className="font-medium">{e.title}</p><p className="whitespace-pre-line text-muted">{e.excerpt}</p></blockquote>)}
      <Link to={`/inbox/${a.conversation_id}`} className="text-pine underline underline-offset-2">Open conversation</Link>
      {a.status === 'pending' && (own ? <Notice tone="warn">You requested this refund, so someone else must decide.</Notice> : <>
        {above && <Notice tone="warn">This is above your limit of {formatMoney(limit, a.currency)}. A manager must approve it.</Notice>}
        <Textarea label="Reason" hint="Required to reject. The customer does not see it." value={reason} onChange={(e) => setReason(e.target.value)} maxLength={1000} />
        <div className="flex justify-end gap-2">
          <Button variant="danger" busy={act.isPending} disabled={reason.trim().length < 3} onClick={() => act.mutate({ path: 'reject', body: { reason: reason.trim() } })}>Reject</Button>
          <Button busy={act.isPending} disabled={above} onClick={() => act.mutate({ path: 'approve', body: { reason: reason.trim() || null } })}>Approve {formatMoney(a.amount_minor, a.currency)}</Button>
        </div>
      </>)}
      {a.status === 'failed' && can('approvals.decide_any') && <div className="flex justify-end"><Button busy={act.isPending} onClick={() => act.mutate({ path: 'retry' })}>Try again</Button></div>}
    </div>
  )
}

type Ticket = {
  id: string; number: number; subject: string; description: string; category: string; priority: string; status: string; assigned_to: string | null; assigned_to_name: string | null
  customer_name: string; created_by: string; sync_status: string; external_ref: string | null; version: number; created_at: string; updated_at: string; conversation_id: string | null
}
type TicketEvent = { id: string; kind: string; data: { from?: string; to?: string; text?: string; result?: string }; actor_type: string; actor_name: string | null; created_at: string }

const priorities = ['low', 'normal', 'high', 'urgent']
const Sync = ({ t }: { t: Ticket }) => <Badge tone={t.sync_status === 'synced' ? 'good' : t.sync_status === 'failed' ? 'bad' : 'warn'}>{t.sync_status === 'synced' ? `Synced (${t.external_ref})` : t.sync_status === 'failed' ? 'Sync failed' : 'Sync pending'}</Badge>
const ticketTone = (s: string): Tone => (s === 'open' ? 'warn' : s === 'resolved' || s === 'closed' ? 'neutral' : 'good')

export function TicketsPage() {
  const me = useMe()
  const [filters, setFilters] = useState({ q: '', status: '', priority: '', assigned_to: '' })
  const list = useInfiniteQuery({
    queryKey: ['tickets', filters], queryFn: ({ pageParam }) => api<Page<Ticket>>(`/tickets${query({ ...filters, cursor: pageParam })}`),
    initialPageParam: '', getNextPageParam: (l) => l.next_cursor, refetchInterval: 10_000,
  })
  const rows = list.data?.pages.flatMap((p) => p.items) ?? []
  return (
    <>
      <PageHeader title="Tickets" />
      <Panel flush>
        <form className="flex flex-wrap items-end gap-2 border-b border-line p-3" onSubmit={(e) => { e.preventDefault(); setFilters(Object.fromEntries(new FormData(e.currentTarget)) as typeof filters) }}>
          <div className="min-w-56 flex-1"><Input label="Subject or number" name="q" type="search" /></div>
          <Select label="Status" name="status"><option value="">All</option>{['open', 'in_progress', 'pending_customer', 'resolved', 'closed'].map((s) => <option key={s} value={s}>{humanize(s)}</option>)}</Select>
          <Select label="Priority" name="priority"><option value="">All</option>{priorities.map((s) => <option key={s} value={s}>{humanize(s)}</option>)}</Select>
          <Select label="Assigned to" name="assigned_to"><option value="">Anyone</option><option value={me.id}>Me</option></Select>
          <Button type="submit" variant="secondary">Filter</Button>
        </form>
        <ErrorNotice error={list.error} />
        {list.isPending ? <Loading /> : !rows.length ? <Empty title="No tickets found" /> : (
          <Table label="Tickets" head={['Number', 'Subject', 'Customer', 'Priority', 'Status', 'Assigned to', 'Ticket system', 'Created']}>
            {rows.map((t) => (
              <tr key={t.id}>
                <td>{t.number}</td><td className="min-w-48"><Link to={`/tickets/${t.id}`} className="font-medium text-pine hover:underline">{t.subject}</Link></td><td>{t.customer_name}</td>
                <td><Badge tone={priorityTone(t.priority)}>{humanize(t.priority)}</Badge></td><td><Badge tone={ticketTone(t.status)}>{humanize(t.status)}</Badge></td>
                <td>{t.assigned_to_name ?? '–'}</td><td><Sync t={t} /></td><td className="whitespace-nowrap">{timeAgo(t.created_at)}</td>
              </tr>
            ))}
          </Table>
        )}
        {list.hasNextPage && <div className="border-t border-line p-3 text-center"><Button variant="quiet" onClick={() => void list.fetchNextPage()}>Load more</Button></div>}
      </Panel>
    </>
  )
}

const describe = (e: TicketEvent, names: Map<string, string>) => {
  const value = (v?: string | null) => (e.kind === 'assignment' ? (v ? names.get(v) ?? 'a team member' : 'nobody') : humanize(v ?? ''))
  if (e.kind === 'created') return 'created the ticket'
  if (e.kind === 'comment') return 'commented'
  if (e.kind === 'sync') return 'could not copy this ticket to the ticket system'
  return `changed ${e.kind} from ${value(e.data.from)} to ${value(e.data.to)}`
}

export function TicketPage() {
  const { id } = useParams()
  const cache = useQueryClient()
  const ticket = useQuery({ queryKey: ['ticket', id], queryFn: () => api<Ticket & { events: TicketEvent[]; next_statuses: string[] }>(`/tickets/${id}`), refetchInterval: 10_000 })
  const team = useQuery({ queryKey: ['team'], queryFn: () => api<{ items: Member[] }>('/team') })
  const refresh = () => { void cache.invalidateQueries({ queryKey: ['ticket', id] }); void cache.invalidateQueries({ queryKey: ['tickets'] }) }
  const patch = useMutation({ mutationFn: (body: object) => api(`/tickets/${id}`, { method: 'PATCH', body }), onSettled: refresh })
  const post = useMutation({ mutationFn: ({ path, body }: { path: string; body?: unknown }) => api(`/tickets/${id}/${path}`, { method: 'POST', body }), onSuccess: refresh })
  if (ticket.isPending) return <Loading />
  if (ticket.error) return <ErrorNotice error={ticket.error} />
  const t = ticket.data
  const names = new Map(team.data?.items.map((m) => [m.id, m.display_name]))
  const change = (body: object) => patch.mutate({ version: t.version, ...body })
  return (
    <>
      <PageHeader title={`${t.number}: ${t.subject}`} actions={<Link to="/tickets" className="text-pine underline underline-offset-2">All tickets</Link>} />
      <div className="space-y-4">
        <ErrorNotice error={patch.error ?? post.error} />
        <div className="grid items-start gap-4 xl:grid-cols-[1fr_20rem]">
          <Panel title="History">
            <p className="max-w-prose whitespace-pre-line">{t.description}</p>
            <ol className="mt-4 space-y-3 border-t border-line pt-4">
              {t.events.map((e) => (
                <li key={e.id}><p><span className="font-medium">{e.actor_name ?? (e.actor_type === 'ai' ? 'AI assistant' : 'System')}</span> {describe(e, names)} <span className="text-xs text-muted">{formatDateTime(e.created_at)}</span></p>
                  {e.data.text && <p className="mt-1 max-w-prose rounded-md bg-slate-soft px-3 py-2 whitespace-pre-line">{e.data.text}</p>}</li>
              ))}
            </ol>
            <form className="mt-4 space-y-2" onSubmit={(e) => { e.preventDefault(); const form = e.currentTarget; post.mutate({ path: 'comments', body: { text: new FormData(form).get('text') } }, { onSuccess: () => form.reset() }) }}>
              <Textarea label="Add a comment" name="text" required maxLength={2000} hint="Only your team sees comments" /><Button type="submit" variant="secondary" busy={post.isPending}>Comment</Button>
            </form>
          </Panel>
          <Panel title="Details">
            <div className="space-y-4">
              <Select label="Status" value={t.status} disabled={patch.isPending || !t.next_statuses.length} onChange={(e) => change({ status: e.target.value })}>{[t.status, ...t.next_statuses].map((s) => <option key={s} value={s}>{humanize(s)}</option>)}</Select>
              <Select label="Priority" value={t.priority} disabled={patch.isPending} onChange={(e) => change({ priority: e.target.value })}>{priorities.map((s) => <option key={s} value={s}>{humanize(s)}</option>)}</Select>
              <Select label="Assigned to" value={t.assigned_to ?? ''} disabled={patch.isPending} onChange={(e) => change({ assigned_to: e.target.value || null })}><option value="">Nobody</option>{team.data?.items.map((m) => <option key={m.id} value={m.id}>{m.display_name}</option>)}</Select>
              <dl className="space-y-1.5"><div><dt className="text-xs text-muted">Customer</dt><dd>{t.customer_name}</dd></div><div><dt className="text-xs text-muted">Category</dt><dd>{humanize(t.category)}</dd></div><div><dt className="text-xs text-muted">Created</dt><dd>{formatDateTime(t.created_at)}, by {t.created_by === 'ai' ? 'the AI assistant' : t.created_by}</dd></div><div><dt className="text-xs text-muted">Ticket system (simulated)</dt><dd><Sync t={t} /></dd></div></dl>
              {t.sync_status === 'failed' && <Button variant="secondary" busy={post.isPending} onClick={() => post.mutate({ path: 'sync' })}>Sync again</Button>}
              {t.conversation_id && <Link to={`/inbox/${t.conversation_id}`} className="block text-pine underline underline-offset-2">Open conversation</Link>}
            </div>
          </Panel>
        </div>
      </div>
    </>
  )
}
