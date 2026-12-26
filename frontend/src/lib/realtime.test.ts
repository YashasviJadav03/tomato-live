import { afterEach, expect, test, vi } from 'vitest'
import { ApiError, toApiError } from './api'
import { countdown, etaText } from './format'
import { connectStream, SseParser } from './sse'

afterEach(() => vi.unstubAllGlobals())

test('parses fragmented CRLF frames, multiline data and comments', () => {
  const parser = new SseParser()
  expect(parser.push(': ping\r\nid: 4\r')).toEqual([])
  expect(parser.push('\nevent: location\r\ndata: one\r\ndata: two\r\n\r\n')).toEqual([
    { event: 'location', id: '4', data: 'one\ntwo' },
  ])
})
test('resumes with Last-Event-ID and stops on the terminal callback', async () => {
  const response = (text: string) => new Response(text, { headers: { 'Content-Type': 'text/event-stream' } })
  const mock = vi.fn().mockResolvedValueOnce(response('id: 7\nevent: reset\ndata: {}\n\n'))
    .mockResolvedValueOnce(response('id: 8\nevent: snapshot\ndata: terminal\n\n'))
  vi.stubGlobal('fetch', mock)
  const states: string[] = []
  await connectStream('/api/orders/test/track', 'fixture', new AbortController().signal,
    (frame) => frame.data !== 'terminal', (state) => states.push(state), async () => {})
  expect(mock).toHaveBeenCalledTimes(2)
  expect(mock.mock.calls[1][1].headers).toMatchObject({ Authorization: 'Bearer fixture', 'Last-Event-ID': '7' })
  expect(states.at(-1)).toBe('Complete')
})
test('returns rate-limit advice and does not retry the stream', async () => {
  const mock = vi.fn().mockResolvedValue(new Response(JSON.stringify({ error: { code: 'RATE_LIMIT_EXCEEDED' } }),
    { status: 429, headers: { 'Retry-After': '12' } }))
  vi.stubGlobal('fetch', mock)
  await expect(connectStream('/api/orders/test/track', 'fixture', new AbortController().signal,
    () => true, () => {}, async () => {})).rejects.toMatchObject({ status: 429, retryAfter: 12, message: expect.stringContaining('12 seconds') })
  expect(mock).toHaveBeenCalledTimes(1)
})
test('normalizes nested server errors', async () => {
  const error = await toApiError(new Response(JSON.stringify({ error: { code: 'OFFER_EXPIRED' } }), { status: 409 }))
  expect(error).toBeInstanceOf(ApiError)
  expect(error.message).toContain('expired')
})
test('distinguishes unavailable ETA, terminal zero, and expired offer deadlines', () => {
  expect([etaText(null), etaText(0), etaText(61)]).toEqual(['Unavailable', '0 min', '2 min'])
  const deadline = '2026-12-25T12:00:10Z'
  expect(countdown(deadline, Date.parse('2026-12-25T12:00:05Z'))).toBe(5)
  expect(countdown(deadline, Date.parse('2026-12-25T12:00:11Z'))).toBe(0)
})
