import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { DailyChart, formatMetric, Metrics } from '../pages/analytics'
import { Composer, Thread, mergeMessages, type Message } from './chat'
import { parseEvents } from './events'

const message = (seq: number, content: string, extra: Partial<Message> = {}): Message => ({
  id: String(seq), seq, author: 'ai', content, created_at: '2026-12-25T10:00:00Z', author_name: null, sources: [], ...extra,
})

beforeEach(() => { Element.prototype.scrollIntoView = vi.fn() })

describe('live updates', () => {
  it('keeps an unfinished event for the next chunk', () => {
    const first = parseEvents('id: 1\nevent: a\ndata: {"x":1}\n\n: keep-alive\n\nevent: b\nda')
    expect(first.events).toEqual([{ event: 'a', data: { x: 1 } }])
    expect(parseEvents(first.rest + 'ta: {"y":2}\n\n').events).toEqual([{ event: 'b', data: { y: 2 } }])
  })
  it('shows a message once and in order, even if it arrives twice', () => {
    const merged = mergeMessages([message(1, 'a'), message(3, 'c')], [message(2, 'b'), message(3, 'c')])
    expect(merged.map((m) => m.seq)).toEqual([1, 2, 3])
  })
})

describe('messages', () => {
  const show = (m: Message) => render(<Thread messages={[m]} stage={null} working={false} viewer="customer" />)

  it('never turns text into markup', () => {
    const { container } = show(message(1, '<img src=x onerror=alert(1)> ![x](https://evil.example/?d=1) <b>hi</b>'))
    expect(container.querySelector('img, b, a')).toBeNull()
    expect(screen.getByText(/onerror=alert/)).toBeInTheDocument()
  })
  it('opens a source and hides labels without one', async () => {
    show(message(1, 'Within 30 days. [S1] Also this. [S7]', { sources: [{ label: 'S1', document_title: 'Returns policy', excerpt: 'You can return most items' }] }))
    expect(screen.queryByText(/S7/)).toBeNull()
    await userEvent.click(screen.getByRole('button', { name: 'Source 1: Returns policy' }))
    expect(screen.getByText('You can return most items')).toBeInTheDocument()
  })
})

describe('sending', () => {
  it('uses the same key when the same text is sent again after a failure', async () => {
    const keys: string[] = []
    let failing = true
    vi.stubGlobal('fetch', vi.fn(async (_: string, init: RequestInit) => {
      keys.push((JSON.parse(String(init.body)) as { client_key: string }).client_key)
      if (failing) throw new TypeError('offline')
      return new Response(JSON.stringify({ message: message(1, 'hello', { author: 'customer' }) }), { status: 202, headers: { 'Content-Type': 'application/json' } })
    }))
    const sent = vi.fn()
    render(<QueryClientProvider client={new QueryClient()}><Composer conversationId="c1" placeholder="Write" onSent={sent} /></QueryClientProvider>)
    const box = screen.getByRole('textbox', { name: 'Message' })
    await userEvent.type(box, 'hello{Enter}')
    expect(await screen.findByRole('alert')).toBeInTheDocument()
    expect(box).toHaveValue('hello')
    failing = false
    await userEvent.type(box, '{Enter}')
    await vi.waitFor(() => expect(sent).toHaveBeenCalled())
    expect(keys[0]).toBe(keys.at(-1))
    expect(box).toHaveValue('')
    vi.unstubAllGlobals()
  })
})

describe('numbers', () => {
  it('says when there is no data instead of showing zero', () => {
    expect(formatMetric({ value: null, unit: 'ratio' })).toBe('No data')
    expect(formatMetric({ value: 0.125, unit: 'ratio' })).toBe('12.5%')
    expect(formatMetric({ value: 7200, unit: 'seconds' })).toBe('2.0 h')
    expect(formatMetric({ value: 0.0123, unit: 'usd' })).toBe('$0.0123')
  })
  it('labels every number with how it came about', () => {
    render(<Metrics items={[{ key: 'c', label: 'Cost', value: 1, unit: 'usd', kind: 'estimated', sample_size: 3, note: '' }]} />)
    expect(screen.getByText('Estimated')).toBeInTheDocument()
    expect(screen.getByText('from 3')).toBeInTheDocument()
  })
  it('offers the chart as a table', async () => {
    render(<DailyChart days={[{ day: '2026-12-24', started: 4, escalated: 1 }]} />)
    await userEvent.click(screen.getByRole('button', { name: 'Show table' }))
    expect(screen.getByRole('cell', { name: '4' })).toBeInTheDocument()
  })
})
