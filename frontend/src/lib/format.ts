import type { Order, Status, TrackEvent } from './types'
export const orderStages: Status[] = ['PLACED', 'ACCEPTED', 'READY', 'PICKED_UP', 'DELIVERED']
export const terminal = (status: Status) => status === 'CANCELLED' || status === 'DELIVERED'
export const label = (word: string) => word.toLowerCase().replace(/[_.]/g, ' ').replace(/^./, (letter) => letter.toUpperCase())
export const shortId = (id: string) => id.slice(0, 8).toUpperCase()
export const stamp = (value?: string | null) => value ? new Date(value).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' }) : '—'
export const etaText = (value?: number | null) => value == null ? 'Unavailable' : value === 0 ? '0 min' : Math.ceil(value / 60) + ' min'
export const km = (meters?: number | null) => meters == null ? '—' : (meters / 1000).toFixed(2) + ' km'
export const countdown = (deadline: string, now: number) => Math.max(0, Math.ceil((Date.parse(deadline) - now) / 1000))
export const money = (total: number, currency: string) => new Intl.NumberFormat(undefined, { style: 'currency', currency }).format(total / 100)

const transitionTime = {
  PLACED: 'created_at', ACCEPTED: 'accepted_at', READY: 'ready_at',
  PICKED_UP: 'picked_up_at', DELIVERED: 'delivered_at', CANCELLED: 'cancelled_at',
} as const

export function applyStatusEvents(order: Order, status: Status, events: TrackEvent[]): Order {
  const timeline = { ...order, status }
  for (const event of events) {
    const field = transitionTime[event.status]
    if (event.occurred_at && !timeline[field]) timeline[field] = event.occurred_at
  }
  return timeline
}
