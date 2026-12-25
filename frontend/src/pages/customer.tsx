import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { Link, NavLink, Outlet, useNavigate, useParams } from 'react-router'
import { api, query, type Page } from '../lib/api'
import { useAuth, useMe } from '../lib/auth'
import { Composer, StatusBadge, Thread, useMessages, type ConversationStatus, type Message } from '../lib/chat'
import { formatDateTime, humanize, timeAgo } from '../lib/format'
import { Badge, Button, Empty, ErrorNotice, Loading, Notice, PageHeader, Panel, Table, useTitle } from '../lib/ui'

type Summary = { id: string; subject: string; status: ConversationStatus; last_message: string; last_message_at: string }
type Conversation = { id: string; subject: string; status: ConversationStatus; assigned_to_name: string | null; ai_working: boolean; rating: number | null }
type Ticket = { id: string; number: number; subject: string; status: string; category: string; created_at: string; updated_at: string }

export function CustomerLayout() {
  const { signOut } = useAuth()
  const me = useMe()
  const link = ({ isActive }: { isActive: boolean }) => `rounded-md px-3 py-1.5 ${isActive ? 'bg-pine-soft font-medium text-pine' : 'hover:bg-slate-soft'}`
  return (
    <div className="flex h-dvh flex-col">
      <header className="flex flex-wrap items-center gap-x-4 gap-y-1 border-b border-line bg-panel px-4 py-2.5">
        <p className="font-semibold text-pine">{me.organization.name}</p>
        <nav aria-label="Main" className="flex gap-1"><NavLink to="/support" className={link}>Support chat</NavLink><NavLink to="/my-tickets" className={link}>Tickets</NavLink></nav>
        <p className="ml-auto hidden text-muted sm:block">{me.display_name}</p>
        <Button variant="quiet" onClick={() => void signOut()}>Sign out</Button>
      </header>
      <Outlet />
    </div>
  )
}

export function SupportPage() {
  const { id } = useParams()
  useTitle('Support chat')
  const navigate = useNavigate()
  const cache = useQueryClient()
  const list = useInfiniteQuery({
    queryKey: ['my-conversations'],
    queryFn: ({ pageParam }) => api<Page<Summary>>(`/conversations${query({ cursor: pageParam })}`),
    initialPageParam: '',
    getNextPageParam: (last) => last.next_cursor,
  })
  const items = list.data?.pages.flatMap((p) => p.items) ?? []
  return (
    <div className="grid min-h-0 flex-1 md:grid-cols-[18rem_1fr]">
      <aside aria-label="Your conversations" className={`min-h-0 overflow-y-auto border-r border-line bg-panel ${id ? 'hidden md:block' : ''}`}>
        <div className="p-3"><Button variant="secondary" className="w-full" onClick={() => void navigate('/support/new')}>New conversation</Button></div>
        <ErrorNotice error={list.error} />
        <ul>
          {items.map((c) => (
            <li key={c.id}>
              <NavLink to={`/support/${c.id}`} className={({ isActive }) => `block border-t border-line px-4 py-3 ${isActive ? 'bg-pine-soft' : 'hover:bg-slate-soft'}`}>
                <span className="flex items-baseline justify-between gap-2"><span className="truncate font-medium">{c.subject}</span><span className="shrink-0 text-xs text-muted">{timeAgo(c.last_message_at)}</span></span>
                <span className="mt-1 block"><StatusBadge status={c.status} /></span>
              </NavLink>
            </li>
          ))}
        </ul>
        {list.hasNextPage && <div className="p-3 text-center"><Button variant="quiet" onClick={() => void list.fetchNextPage()}>Show older</Button></div>}
      </aside>
      {id && id !== 'new' ? <Chat key={id} id={id} /> : (
        <section className={`flex min-h-0 flex-col ${id ? '' : 'hidden md:flex'}`}>
          <div className="grid flex-1 place-items-center p-6 text-center">
            <div className="max-w-md">
              <h1 className="text-xl font-semibold tracking-tight">How can we help?</h1>
              <p className="mt-1 text-muted">Our AI assistant answers from our published policies and can check your orders. You can ask for a person at any time.</p>
            </div>
          </div>
          <Composer autoFocus placeholder="Ask about an order, a return or our policies" onSent={(s) => { void cache.invalidateQueries({ queryKey: ['my-conversations'] }); void navigate(`/support/${s.id}`) }} />
        </section>
      )}
    </div>
  )
}

function Chat({ id }: { id: string }) {
  const cache = useQueryClient()
  const conversation = useQuery({ queryKey: ['conversation', id], queryFn: () => api<Conversation>(`/conversations/${id}`) })
  const refresh = () => { void cache.invalidateQueries({ queryKey: ['conversation', id] }); void cache.invalidateQueries({ queryKey: ['my-conversations'] }) }
  const messages = useMessages(id, refresh)
  const act = useMutation({ mutationFn: ({ path, body }: { path: string; body?: unknown }) => api(`/conversations/${id}/${path}`, { method: 'POST', body }), onSuccess: refresh })
  if (messages.isPending || conversation.isPending) return <Loading />
  if (messages.error || conversation.error) return <div className="p-4"><ErrorNotice error={messages.error ?? conversation.error} /></div>
  const c = conversation.data
  const last = messages.data.at(-1)
  const rate = (m: Message, value: boolean) => {
    act.mutate({ path: 'feedback', body: { message_id: m.id, is_helpful: value } })
    messages.add([{ ...m, is_helpful: value }])
  }
  const ended = c.status === 'resolved' || c.status === 'closed'
  return (
    <section aria-label="Conversation" className="flex min-h-0 flex-col">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 border-b border-line bg-panel px-4 py-2">
        <Link to="/support" className="text-pine md:hidden">Back</Link>
        <h1 className="min-w-0 flex-1 truncate font-semibold">{c.subject}</h1>
        <StatusBadge status={c.status} />
        {c.status === 'ai_active' && <>
          <Button variant="quiet" onClick={() => act.mutate({ path: 'request-human' })}>Talk to a person</Button>
          <Button variant="quiet" onClick={() => act.mutate({ path: 'finish' })}>End chat</Button>
        </>}
      </div>
      {!messages.connected && <Notice tone="warn">Reconnecting. Your messages are safe.</Notice>}
      <ErrorNotice error={act.error} />
      <Thread viewer="customer" messages={messages.data} stage={messages.stage}
        working={c.status === 'ai_active' && (messages.stage !== null || c.ai_working || last?.author === 'customer')}
        footer={(m) => m.author === 'ai' && (
          <span className="mt-1 flex gap-1 text-xs text-muted">
            {m.is_helpful === null || m.is_helpful === undefined ? <>
              <button type="button" className="rounded px-1 hover:text-ink hover:underline" onClick={() => rate(m, true)}>Helpful</button>
              <button type="button" className="rounded px-1 hover:text-ink hover:underline" onClick={() => rate(m, false)}>Not helpful</button>
            </> : <span className="px-1">Thanks for your feedback</span>}
          </span>
        )} />
      {ended && (c.rating
        ? <p className="border-t border-line p-3 text-center text-muted">You rated this conversation {c.rating} out of 5. Thank you.</p>
        : <fieldset className="flex flex-wrap items-center justify-center gap-2 border-t border-line p-3">
            <legend className="sr-only">Rate this conversation</legend>
            <span>How was this conversation?</span>
            {[1, 2, 3, 4, 5].map((n) => <Button key={n} variant="secondary" className="size-9 px-0" aria-label={`${n} out of 5`} onClick={() => act.mutate({ path: 'feedback', body: { rating: n } })}>{n}</Button>)}
            <span className="text-xs text-muted">1 is poor, 5 is great</span>
          </fieldset>)}
      {c.status !== 'closed' && <Composer conversationId={id} placeholder={c.status === 'waiting_for_human' ? 'Add details while you wait' : 'Write a message'}
        onSent={(s) => { messages.add([s.message]); refresh() }} />}
    </section>
  )
}

export function MyTicketsPage() {
  const [open, setOpen] = useState<string | null>(null)
  const tickets = useQuery({ queryKey: ['my-tickets'], queryFn: () => api<Page<Ticket>>('/tickets?limit=100') })
  return (
    <main className="min-h-0 flex-1 overflow-y-auto p-4 lg:p-6">
      <PageHeader title="Your tickets" description="Work that our team is following up on" />
      <Panel flush>
        <ErrorNotice error={tickets.error} />
        {tickets.isPending ? <Loading /> : !tickets.data?.items.length ? <Empty title="No tickets">When something needs follow-up, it appears here.</Empty> : (
          <Table label="Your tickets" head={['Number', 'Subject', 'Status', 'Updated']}>
            {tickets.data.items.map((t) => (
              <tr key={t.id}>
                <td>{t.number}</td>
                <td><button type="button" aria-expanded={open === t.id} className="text-left font-medium text-pine hover:underline" onClick={() => setOpen(open === t.id ? null : t.id)}>{t.subject}</button>
                  {open === t.id && <TicketHistory id={t.id} />}</td>
                <td><Badge tone={t.status === 'resolved' || t.status === 'closed' ? 'good' : 'warn'}>{humanize(t.status)}</Badge></td>
                <td className="whitespace-nowrap">{formatDateTime(t.updated_at)}</td>
              </tr>
            ))}
          </Table>
        )}
      </Panel>
    </main>
  )
}

function TicketHistory({ id }: { id: string }) {
  const ticket = useQuery({ queryKey: ['ticket', id], queryFn: () => api<{ description: string; events: { id: string; kind: string; data: { to?: string }; created_at: string }[] }>(`/tickets/${id}`) })
  if (!ticket.data) return <Loading />
  return (
    <div className="mt-2 max-w-xl space-y-1 text-muted">
      <p className="whitespace-pre-line">{ticket.data.description}</p>
      {ticket.data.events.map((e) => <p key={e.id} className="text-xs">{formatDateTime(e.created_at)}: {e.kind === 'created' ? 'Created' : `Changed to ${humanize(e.data.to ?? '').toLowerCase()}`}</p>)}
    </div>
  )
}
