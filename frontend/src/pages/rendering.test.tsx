import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { afterEach, expect, test, vi } from 'vitest'
import { SessionProvider } from '../app/session'
import { Timeline } from '../components/ui'
import { applyStatusEvents } from '../lib/format'
import type { Order } from '../lib/types'
import { Protect } from './access'
import { SupportAnswer } from './customer'
import { RouteResult } from './portals'

vi.mock('../components/map-panel', () => ({ MapPanel: () => null }))
afterEach(cleanup)

test('protects the rider route when signed out', () => {
  render(<QueryClientProvider client={new QueryClient()}><MemoryRouter><SessionProvider>
    <Protect role="rider"><p>Private rider details</p></Protect>
  </SessionProvider></MemoryRouter></QueryClientProvider>)
  expect(screen.getByText('Rider access required')).toBeTruthy()
  expect(screen.queryByText('Private rider details')).toBeNull()
})
test('shows timestamped transitions and cancellation', () => {
  const order: Order = { id: 'order', status: 'CANCELLED', payment_status: 'PENDING', total: 100,
    currency: 'INR', restaurant_id: 'restaurant', created_at: '2026-12-25T12:00:00Z',
    updated_at: '2026-12-25T12:01:00Z', cancelled_at: '2026-12-25T12:01:00Z' }
  render(<Timeline order={order} />)
  expect(screen.getByText('Placed')).toBeTruthy()
  expect(screen.getByText('Cancelled')).toBeTruthy()
  expect(screen.queryByText('Delivered')).toBeNull()
})
test('shows actual grounded evidence and tools with missing ETA', () => {
  render(<SupportAnswer result={{ answer: 'Payment is pending.', status: 'PLACED', eta_seconds: null,
    grounded: true, response_mode: 'deterministic_fallback', delay_reason: 'PAYMENT_PENDING', tools_used: ['get_order_snapshot'] }} />)
  expect(screen.getByText('Payment is pending.')).toBeTruthy()
  expect(screen.getByText('ETA Unavailable')).toBeTruthy()
  expect(screen.getByText('get_order_snapshot')).toBeTruthy()
})

test('uses a persisted status event while the order read catches up', () => {
  const order: Order = { id: 'order', status: 'READY', payment_status: 'SUCCEEDED', total: 100,
    currency: 'INR', restaurant_id: 'restaurant', created_at: '2026-12-25T12:00:00Z',
    updated_at: '2026-12-25T12:01:00Z' }
  const occurredAt = '2026-12-25T12:02:00Z'
  const timeline = applyStatusEvents(order, 'PICKED_UP', [
    { order_id: 'order', order_version: 4, status: 'PICKED_UP', occurred_at: occurredAt },
  ])
  expect(timeline.picked_up_at).toBe(occurredAt)
  expect(timeline.status).toBe('PICKED_UP')
  expect(order.picked_up_at).toBeUndefined()
})
test('renders planner sequence and estimated batching savings', () => {
  render(<RouteResult plan={{ classification: 'BATCHED', reason: 'compatible', active_assignment_count: 2,
    stops: [{ order_id: 'first', kind: 'PICKUP', arrival_seconds: 7, coordinates: { lat: 23, lng: 72 } }],
    baseline_distance_meters: 4000, total_distance_meters: 2000, distance_saved_meters: 2000,
    additional_delay_seconds: { first: 30 } }} />)
  expect(screen.getByText('Batched')).toBeTruthy()
  expect(screen.getByText('Pickup #FIRST')).toBeTruthy()
  expect(screen.getByText('2.00 km · 50.0%')).toBeTruthy()
  expect(screen.getByText('Order #FIRST delay: 30 s')).toBeTruthy()
})
