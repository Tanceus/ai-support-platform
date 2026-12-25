import { useEffect, useRef, useState } from 'react'
import { rawRequest } from './api'

export type StreamEvent = { event: string; data: unknown }

/** Split a Server-Sent Events buffer into finished events and the unfinished rest. */
export function parseEvents(buffer: string): { events: StreamEvent[]; rest: string } {
  const blocks = buffer.split('\n\n')
  const rest = blocks.pop() ?? ''
  const events: StreamEvent[] = []
  for (const block of blocks) {
    let event = ''
    let data = ''
    for (const line of block.split('\n')) {
      if (line.startsWith('event: ')) event = line.slice(7)
      if (line.startsWith('data: ')) data += line.slice(6)
    }
    if (event && data) events.push({ event, data: JSON.parse(data) })
  }
  return { events, rest }
}

/**
 * Live updates for one conversation. Reads the stream with fetch, so that the token stays in a
 * header, and reconnects from the last message it has seen.
 */
export function useConversationEvents(id: string | undefined, lastSeq: number, onEvent: (e: StreamEvent) => void) {
  const [connected, setConnected] = useState(true)
  const seq = useRef(lastSeq)
  const handler = useRef(onEvent)
  useEffect(() => {
    seq.current = lastSeq
    handler.current = onEvent
  })
  useEffect(() => {
    if (!id) return
    const abort = new AbortController()
    const run = async () => {
      let wait = 500
      while (!abort.signal.aborted) {
        try {
          const response = await rawRequest(`/conversations/${id}/events?after_seq=${seq.current}`, { signal: abort.signal })
          const reader = response.body!.pipeThrough(new TextDecoderStream()).getReader()
          setConnected(true)
          wait = 500
          let buffer = ''
          for (;;) {
            const { value, done } = await reader.read()
            if (done) break
            const parsed = parseEvents(buffer + value)
            buffer = parsed.rest
            parsed.events.forEach((e) => handler.current(e))
          }
        } catch {
          if (abort.signal.aborted) return
          setConnected(false)
          await new Promise((resolve) => setTimeout(resolve, wait))
          wait = Math.min(wait * 2, 10_000)
        }
      }
    }
    void run()
    return () => abort.abort()
  }, [id])
  return connected
}
