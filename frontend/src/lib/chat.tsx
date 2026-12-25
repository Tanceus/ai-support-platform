import { useCallback, useEffect, useRef, useState, type FormEvent, type KeyboardEvent, type ReactNode } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from './api'
import { useConversationEvents, type StreamEvent } from './events'
import { Badge, Button, ErrorNotice, type Tone } from './ui'

export type Source = { label: string; document_title: string; excerpt: string; document_id?: string; version_no?: number; rerank_score?: number }
export type Message = {
  id: string; seq: number; author: 'customer' | 'ai' | 'agent' | 'system'; content: string; created_at: string
  author_name: string | null; sources: Source[]; is_helpful?: boolean | null
}
export type ConversationStatus = 'ai_active' | 'waiting_for_human' | 'human_active' | 'resolved' | 'closed'

export const statusLabel: Record<ConversationStatus, string> = {
  ai_active: 'With AI', waiting_for_human: 'Waiting for a person', human_active: 'With our team', resolved: 'Resolved', closed: 'Closed',
}
const statusTone: Record<ConversationStatus, Tone> = {
  ai_active: 'neutral', waiting_for_human: 'warn', human_active: 'good', resolved: 'neutral', closed: 'neutral',
}
export const StatusBadge = ({ status }: { status: ConversationStatus }) => <Badge tone={statusTone[status]}>{statusLabel[status]}</Badge>

const stages: Record<string, string> = {
  thinking: 'Reading your message', searching: 'Searching our policies', checking_order: 'Checking your order',
  checking_account: 'Checking your account', creating_ticket: 'Creating a ticket', requesting_review: 'Requesting a review',
  sending: 'Sending an email', verifying: 'Checking the answer', handing_over: 'Connecting you to our team',
}

/** Merge by sequence number, so a message that arrives twice is shown once. */
export function mergeMessages(old: Message[], fresh: Message[]): Message[] {
  const bySeq = new Map(old.map((m) => [m.seq, m]))
  fresh.forEach((m) => bySeq.set(m.seq, m))
  return [...bySeq.values()].sort((a, b) => a.seq - b.seq)
}

export function useMessages(id: string | undefined, onChange: () => void) {
  const cache = useQueryClient()
  const [stage, setStage] = useState<string | null>(null)
  const key = ['messages', id]
  const messages = useQuery({ queryKey: key, enabled: !!id, queryFn: async () => (await api<{ items: Message[] }>(`/conversations/${id}/messages`)).items })
  const add = useCallback((fresh: Message[]) => {
    cache.setQueryData<Message[]>(['messages', id], (old) => mergeMessages(old ?? [], fresh))
  }, [cache, id])
  const last = messages.data?.at(-1)?.seq ?? 0
  const connected = useConversationEvents(messages.data ? id : undefined, last, (e: StreamEvent) => {
    if (e.event === 'turn.status') setStage((e.data as { stage: string }).stage)
    if (e.event === 'message.created') {
      add([e.data as Message])
      if ((e.data as Message).author !== 'customer') setStage(null)
      onChange()
    }
    if (e.event === 'conversation.updated') {
      if (!(e.data as { ai_working: boolean }).ai_working) setStage(null)
      onChange()
    }
  })
  return { ...messages, add, stage, connected }
}

/** Shows [S1] as a button that opens the source. Text is never interpreted as HTML. */
function Content({ message, onSource }: { message: Message; onSource: (label: string) => void }) {
  const parts: ReactNode[] = message.content.split(/(\[S\d+\])/).map((part, i) => {
    const label = /^\[(S\d+)\]$/.exec(part)?.[1]
    if (!label) return part
    const index = message.sources.findIndex((s) => s.label === label)
    const source = message.sources[index]
    if (!source) return null
    return (
      <button key={i} type="button" onClick={() => onSource(label)} aria-label={`Source ${index + 1}: ${source.document_title}`}
        className="mx-0.5 inline-flex size-4.5 items-center justify-center rounded bg-pine-soft align-text-top text-[0.6875rem] font-semibold text-pine hover:bg-pine hover:text-white">{index + 1}</button>
    )
  })
  return <p className="whitespace-pre-wrap break-words">{parts}</p>
}

const timeFormat = new Intl.DateTimeFormat(undefined, { timeStyle: 'short' })

function Bubble({ message, mine, footer }: { message: Message; mine: boolean; footer?: ReactNode }) {
  const [open, setOpen] = useState<string | null>(null)
  if (message.author === 'system')
    return <li className="mx-auto max-w-md py-1 text-center text-xs text-muted">{message.content}</li>
  const name = { ai: 'AI assistant', agent: message.author_name ?? 'Support team', customer: 'Customer', system: '' }[message.author]
  const source = message.sources.find((s) => s.label === open)
  return (
    <li className={`flex max-w-[min(38rem,88%)] flex-col ${mine ? 'ml-auto items-end' : 'items-start'}`}>
      <p className="mb-1 text-xs text-muted">{mine ? 'You' : name} · {timeFormat.format(new Date(message.created_at))}</p>
      <div className={`rounded-lg px-3.5 py-2.5 ${mine ? 'bg-pine text-white' : message.author === 'agent' ? 'border border-pine/25 bg-pine-soft' : 'border border-line bg-panel'}`}>
        <Content message={message} onSource={(l) => setOpen(open === l ? null : l)} />
      </div>
      {source && (
        <blockquote className="mt-1.5 w-full border-l-2 border-pine/40 bg-panel px-3 py-2 text-xs">
          <p className="font-medium">{source.document_title}{source.version_no && `, version ${source.version_no}`}</p>
          <p className="mt-1 whitespace-pre-line text-muted">{source.excerpt}</p>
        </blockquote>
      )}
      {footer}
    </li>
  )
}

export function Thread({ messages, stage, working, viewer, footer }: {
  messages: Message[]; stage: string | null; working: boolean; viewer: 'customer' | 'staff'; footer?: (m: Message) => ReactNode
}) {
  const end = useRef<HTMLDivElement>(null)
  const count = messages.length
  useEffect(() => { end.current?.scrollIntoView({ block: 'nearest' }) }, [count, stage, working])
  return (
    <div className="flex-1 overflow-y-auto px-4 py-5" role="log" aria-label="Messages" tabIndex={0}>
      <ol className="flex flex-col gap-4">
        {messages.map((m) => (
          <Bubble key={m.seq} message={m} mine={viewer === 'customer' ? m.author === 'customer' : m.author === 'agent'} footer={footer?.(m)} />
        ))}
      </ol>
      {working && (
        <p role="status" className="mt-4 flex items-center gap-2 text-muted">
          <span aria-hidden className="size-2 animate-pulse rounded-full bg-pine" />{stages[stage ?? 'thinking'] ?? 'Working'}…
        </p>
      )}
      <div ref={end} />
    </div>
  )
}

type Sent = { id?: string; message: Message }

export function Composer({ conversationId, placeholder, onSent, disabled, autoFocus }: {
  conversationId?: string; placeholder: string; onSent: (sent: Sent) => void; disabled?: boolean; autoFocus?: boolean
}) {
  const [text, setText] = useState('')
  // A retry of the same text uses the same key, so that it can never be sent twice.
  const key = useRef(crypto.randomUUID())
  const send = useMutation({
    mutationFn: (content: string) => conversationId
      ? api<Sent>(`/conversations/${conversationId}/messages`, { method: 'POST', body: { content, client_key: key.current } })
      : api<Sent>('/conversations', { method: 'POST', body: { content }, key: key.current }),
    onSuccess: (sent) => { setText(''); key.current = crypto.randomUUID(); onSent(sent) },
  })
  const submit = (e?: FormEvent) => { e?.preventDefault(); if (text.trim() && !send.isPending) send.mutate(text.trim()) }
  const onKeyDown = (e: KeyboardEvent) => {
    if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); submit() }
  }
  return (
    <form onSubmit={submit} className="border-t border-line bg-panel p-3">
      <ErrorNotice error={send.error} />
      <div className="flex items-end gap-2">
        <textarea aria-label="Message" value={text} rows={2} maxLength={4000} disabled={disabled} placeholder={placeholder} autoFocus={autoFocus} onKeyDown={onKeyDown}
          onChange={(e) => { setText(e.target.value); key.current = crypto.randomUUID() }}
          className="min-h-11 flex-1 resize-none rounded-md border border-line bg-panel px-3 py-2 placeholder:text-muted/70 disabled:bg-slate-soft" />
        <Button type="submit" busy={send.isPending} disabled={disabled || !text.trim()}>Send</Button>
      </div>
    </form>
  )
}
