import { ApiError, toApiError } from './api'

export interface Frame { event: string; data: string; id?: string }
export class SseParser {
  private buffer = ''
  private event = 'message'
  private id: string | undefined
  private data: string[] = []

  push(chunk: string): Frame[] {
    this.buffer += chunk
    const frames: Frame[] = []
    while (true) {
      const lineEnd = /[\r\n]/.exec(this.buffer)
      if (!lineEnd) break
      const index = lineEnd.index
      if (this.buffer[index] === '\r' && index === this.buffer.length - 1) break
      const line = this.buffer.slice(0, index)
      this.buffer = this.buffer.slice(index + (this.buffer.slice(index, index + 2) === '\r\n' ? 2 : 1))
      if (line === '') {
        if (this.data.length) frames.push({ event: this.event, data: this.data.join('\n'), id: this.id })
        this.event = 'message'
        this.data = []
      } else if (!line.startsWith(':')) {
        const colon = line.indexOf(':')
        const field = colon === -1 ? line : line.slice(0, colon)
        const value = colon === -1 ? '' : line.slice(colon + 1).replace(/^ /, '')
        if (field === 'data') this.data.push(value)
        if (field === 'event') this.event = value
        if (field === 'id' && !value.includes('\0')) this.id = value
      }
    }
    return frames
  }
}

export type StreamState = 'Connecting' | 'Live' | 'Reconnecting' | 'Complete'
export async function connectStream(
  url: string, token: string, signal: AbortSignal, onFrame: (frame: Frame) => boolean,
  onState: (state: StreamState) => void,
  wait: (ms: number, signal: AbortSignal) => Promise<void> = pause,
  initialCursor?: string,
) {
  let cursor = initialCursor
  for (let attempt = 0; attempt <= 6 && !signal.aborted; attempt++) {
    onState(attempt === 0 ? 'Connecting' : 'Reconnecting')
    const connection = new AbortController()
    const connectionSignal = AbortSignal.any([signal, connection.signal])
    let timeout = setTimeout(() => connection.abort(), 45000)
    try {
      const headers: Record<string, string> = { Authorization: 'Bearer ' + token, Accept: 'text/event-stream' }
      if (cursor) headers['Last-Event-ID'] = cursor
      const response = await fetch(url, { signal: connectionSignal, headers, cache: 'no-store' })
      if (!response.ok) throw await toApiError(response)
      if (!response.body || !response.headers.get('content-type')?.includes('text/event-stream')) {
        throw new ApiError(502, 'STREAM_UNAVAILABLE', 'Tracking stream is unavailable.')
      }
      onState('Live')
      const reader = response.body.getReader()
      const parser = new SseParser()
      const decoder = new TextDecoder()
      try {
        while (!signal.aborted) {
          const result = await reader.read()
          clearTimeout(timeout)
          timeout = setTimeout(() => connection.abort(), 45000)
          const frames = parser.push(decoder.decode(result.value, { stream: !result.done }))
          for (const frame of frames) {
            if (frame.id !== undefined) cursor = frame.id
            if (!onFrame(frame)) { onState('Complete'); return }
          }
          if (result.done) break
        }
      } finally { await reader.cancel().catch(() => undefined); reader.releaseLock() }
    } catch (error) {
      if (signal.aborted) return
      if (error instanceof ApiError && error.status >= 400 && error.status < 500) throw error
    } finally {
      clearTimeout(timeout)
    }
    if (signal.aborted) return
    if (attempt < 6) {
      onState('Reconnecting')
      await wait(Math.min(1000 * 2 ** attempt, 15000), signal)
    }
  }
  if (!signal.aborted) throw new Error('Tracking disconnected. Use reconnect to try again.')
}

function pause(ms: number, signal: AbortSignal) {
  return new Promise<void>((resolve) => {
    if (signal.aborted) { resolve(); return }
    const timer = setTimeout(done, ms)
    function done() { clearTimeout(timer); signal.removeEventListener('abort', done); resolve() }
    signal.addEventListener('abort', done, { once: true })
  })
}
