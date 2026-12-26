import type { Status } from './types'
export const orderStages: Status[] = ['PLACED', 'ACCEPTED', 'READY', 'PICKED_UP', 'DELIVERED']
export const terminal = (status: Status) => status === 'CANCELLED' || status === 'DELIVERED'
export const label = (word: string) => word.toLowerCase().replace(/[_.]/g, ' ').replace(/^./, (letter) => letter.toUpperCase())
export const shortId = (id: string) => id.slice(0, 8).toUpperCase()
export const stamp = (value?: string | null) => value ? new Date(value).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' }) : '—'
export const etaText = (value?: number | null) => value == null ? 'Unavailable' : value === 0 ? '0 min' : Math.ceil(value / 60) + ' min'
export const km = (meters?: number | null) => meters == null ? '—' : (meters / 1000).toFixed(2) + ' km'
export const countdown = (deadline: string, now: number) => Math.max(0, Math.ceil((Date.parse(deadline) - now) / 1000))
export const money = (total: number, currency: string) => new Intl.NumberFormat(undefined, { style: 'currency', currency }).format(total / 100)
