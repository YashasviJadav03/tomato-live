import { useEffect, useMemo, useRef, useState } from 'react'
import { useMutation } from '@tanstack/react-query'
import { ArrowLeft, ArrowRight, Bike, CircleHelp, Clock3, MapPin, MessageSquare, Plus, Radio, RefreshCw, Send } from 'lucide-react'
import { Link, useNavigate, useParams } from 'react-router'
import { useRead, queryClient } from '../app/query'
import { useSession } from '../app/session'
import { Badge, Empty, ErrorBox, Loading, Timeline } from '../components/ui'
import { MapPanel } from '../components/map-panel'
import type { MapMark } from '../components/city-map'
import { api } from '../lib/api'
import { applyStatusEvents, etaText, label, shortId, stamp, terminal } from '../lib/format'
import { connectStream, type StreamState } from '../lib/sse'
import { center, type Answer, type Order, type OrderPage, type Point, type Snapshot, type TrackEvent } from '../lib/types'

export function Customer() {
  const { actors, session } = useSession()
  const navigate = useNavigate()
  const list = useRead<OrderPage>('/api/console/orders?limit=25', { poll: 15000 })
  const [manual, setManual] = useState('')
  const [key, setKey] = useState(() => crypto.randomUUID())
  const create = useMutation({
    mutationFn: () => api<Order>('/api/orders', {
      token: session?.token, headers: { 'Idempotency-Key': key },
      body: { restaurant_id: actors?.restaurants[0].id, total: 100, delivery_location: { lat: center.lat + 0.006, lng: center.lng + 0.008 } },
    }),
    onSuccess: (order) => { setKey(crypto.randomUUID()); navigate('/customer/' + order.id) },
  })
  return <div className="page customer-theme"><div className="page-heading"><div><span className="eyebrow"><MapPin size={14} /> CUSTOMER WORKSPACE</span><h1>Your deliveries</h1><p>Follow your order and get grounded support.</p></div>
    {actors && session?.demo && <button className="button primary" disabled={create.isPending} onClick={() => create.mutate()}><Plus size={17} /> {create.isPending ? 'Creating…' : 'Create synthetic order'}</button>}</div>
    <ErrorBox error={create.error || list.error} />
    <section className="panel"><div className="panel-head"><div><h2>Recent orders</h2><p>{actors && session?.demo ? 'Synthetic orders need payment from the authorized server-side tool.' : 'Orders owned by your account'}</p></div></div>
      {list.isPending ? <Loading /> : list.data?.items.length ? <ul className="record-list">{list.data.items.map((order) =>
        <li key={order.id}><Link to={'/customer/' + order.id}><span><strong>#{shortId(order.id)}</strong><small>{order.restaurant_name}</small></span><Badge value={order.status} /><ArrowRight size={16} /></Link></li>
      )}</ul> : <Empty title="No orders yet" />}
    </section>
    <form className="panel form inline-form" onSubmit={(event) => { event.preventDefault(); navigate('/customer/' + encodeURIComponent(manual.trim())) }}>
      <label>Order ID<input value={manual} onChange={(e) => setManual(e.target.value)} placeholder="Full order UUID" required pattern="[0-9a-fA-F-]{36}" /></label>
      <button className="button" type="submit">Track order <ArrowRight size={16} /></button>
    </form>
  </div>
}

export function CustomerOrder() {
  const { id } = useParams()
  return id ? <Tracking key={id} id={id} /> : <Empty title="Order ID required" />
}

function Tracking({ id }: { id: string }) {
  const { session } = useSession()
  const token = session?.token
  const path = '/api/orders/' + encodeURIComponent(id)
  const server = useRead<Order>(path)
  const pickup = useRead<Point>('/api/console/orders/' + encodeURIComponent(id) + '/pickup')
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null)
  const [changes, setChanges] = useState<TrackEvent[]>([])
  const [connection, setConnection] = useState<StreamState>('Connecting')
  const [failure, setFailure] = useState<unknown>()
  const [retry, setRetry] = useState(0)
  const cursor = useRef<string | undefined>(undefined)
  const done = useRef(false)
  useEffect(() => {
    if (!token || done.current) return
    const controller = new AbortController()
    void connectStream(path + '/track', token, controller.signal, (frame) => {
      if (frame.id !== undefined) cursor.current = frame.id
      if (['snapshot', 'reset', 'location', 'availability'].includes(frame.event)) {
        let event: Snapshot
        try { event = JSON.parse(frame.data) as Snapshot } catch { return true }
        if (event.order_id !== id) return true
        setSnapshot((previous) => !previous || event.order_version >= previous.order_version ? event : previous)
        if (frame.event === 'reset') setChanges([])
        if (terminal(event.status)) { done.current = true; return false }
      } else if (frame.event === 'status' || frame.event === 'assignment') {
        let event: TrackEvent
        try { event = JSON.parse(frame.data) as TrackEvent } catch { return true }
        if (event.order_id === id) {
          if (frame.event === 'status') {
            setChanges((items) => items.some((item) => item.order_version === event.order_version) ? items : [...items.slice(-19), event])
          }
          void queryClient.invalidateQueries({ queryKey: [session?.actor.id, path] })
        }
      }
      return true
    }, setConnection, undefined, cursor.current).catch((error: unknown) => {
      if (!controller.signal.aborted) setFailure(error)
    })
    return () => controller.abort()
  }, [id, path, retry, session?.actor.id, token])
  const order = server.data
  const event = changes.at(-1)
  const catchingUp = !!event && event.order_version > (snapshot?.order_version ?? 0)
  const status = catchingUp ? event.status : snapshot?.status ?? order?.status
  const fit = useMemo(
    () => [pickup.data, order?.delivery_location].filter((point): point is Point => !!point),
    [order?.delivery_location, pickup.data],
  )
  const markers = useMemo(() => {
    const result: MapMark[] = []
    if (pickup.data) result.push({ ...pickup.data, id: 'pickup', kind: 'pickup', name: 'Restaurant pickup' })
    if (order?.delivery_location) result.push({ ...order.delivery_location, id: 'destination', kind: 'delivery', name: 'Destination' })
    if (snapshot?.location && snapshot.rider_online && status && !terminal(status)) {
      result.push({ ...snapshot.location, id: 'rider', kind: 'rider', name: 'Reported rider position' })
    }
    return result
  }, [order, pickup.data, snapshot, status])
  if (server.isError && !order) return <div className="page customer-theme narrow"><Link className="button" to="/customer"><ArrowLeft size={16} /> Orders</Link><ErrorBox error={server.error} /></div>
  if (!order || !status) return <div className="page customer-theme"><Loading /></div>
  return <div className="page customer-theme"><Link className="text-link back" to="/customer"><ArrowLeft size={15} /> Your deliveries</Link>
    <div className="page-heading"><div><span className="eyebrow"><MapPin size={14} /> ORDER TRACKING</span><h1>Order #{shortId(id)}</h1><p className="order-id">{id}</p></div><Badge value={status} /></div>
    <div className="customer-grid"><div className="customer-main">
      <section className="panel tracker">
        <div className="panel-head"><div><h2><Clock3 size={17} /> Estimated arrival</h2><p>Server estimate</p></div>
          <div className="eta">{status === 'DELIVERED' ? 'Delivered' : status === 'CANCELLED' ? 'Cancelled' : catchingUp ? 'Updating…' : etaText(snapshot?.eta_seconds)}</div></div>
        <MapPanel markers={markers} fit={fit} title="Delivery area" />
        <div className="tracking-info"><Badge value={failure ? 'Disconnected' : connection} />
          <span><Bike size={15} /> {terminal(status) ? 'Tracking ended' : snapshot?.rider_online === false ? 'Rider offline or stale' : snapshot?.location ? (session?.demo ? 'Synthetic position · ' : 'Position update · ') + stamp(snapshot.location_timestamp) : 'Waiting for rider location'}</span>
          {failure != null && <button className="button" onClick={() => { setFailure(undefined); setRetry((value) => value + 1) }}><RefreshCw size={15} /> Reconnect</button>}</div>
        <ErrorBox error={failure} />
      </section>
      <section className="panel"><div className="panel-head"><div><h2><Radio size={17} /> Order timeline</h2><p>Confirmed lifecycle transitions</p></div></div><Timeline order={applyStatusEvents(order, status, changes)} /></section>
    </div><SupportPanel id={id} /></div>
  </div>
}

export function SupportPanel({ id }: { id: string }) {
  const { session } = useSession()
  const [question, setQuestion] = useState('')
  const [conversation, setConversation] = useState<{ question: string; result: Answer }[]>([])
  const ask = useMutation({
    mutationFn: (text: string) => api<Answer>('/api/support/ask', { token: session?.token, body: { order_id: id, question: text } }),
    onSuccess: (result, text) => { setConversation((previous) => [...previous.slice(-7), { result, question: text }]); setQuestion('') },
  })
  return <section className="panel support-panel"><div className="panel-head"><div><h2><MessageSquare size={18} /> Order support</h2><p>Answers based on your order</p></div><CircleHelp size={17} /></div>
    <div className="quick-actions">{['Where is my order?', 'Why is my order late?', 'What is the estimated arrival time?'].map((text) =>
      <button className="button" key={text} disabled={ask.isPending} onClick={() => ask.mutate(text)}>{text}</button>)}</div>
    <div className="conversation" aria-live="polite">
      {conversation.map(({ question: asked, result }, index) => <div key={index}><p className="question">{asked}</p><SupportAnswer result={result} /></div>)}
      {ask.isPending && <p role="status">Checking your order…</p>}
    </div>
    <ErrorBox error={ask.error} />
    <form className="form support-form" onSubmit={(event) => { event.preventDefault(); if (question.trim()) ask.mutate(question.trim()) }}>
      <label htmlFor="support-question">Ask about this order</label><div><input id="support-question" value={question} maxLength={500} onChange={(event) => setQuestion(event.target.value)} placeholder="Type a question" required />
        <button type="submit" className="button primary" aria-label="Send support question" disabled={ask.isPending || !question.trim()}><Send size={16} /></button></div>
    </form>
  </section>
}
export function SupportAnswer({ result }: { result: Answer }) {
  const evidence = result.delay?.evidence
  return <article className="answer"><p>{result.answer}</p><div className="answer-badges">
    {result.status && <Badge value={result.status} />}<span className="chip">ETA {etaText(result.eta_seconds)}</span></div>
    {result.delay_reason && <p className="muted">{label(result.delay_reason)}{result.delay?.confirmed_delay ? ' · Confirmed delay' : ''}</p>}
    <details><summary>Evidence and tools</summary>
      <p>{label(result.response_mode)}{result.grounded ? ' · Grounded' : ''}</p>
      {evidence && <p>Payment {label(evidence.payment_status)} · {evidence.dispatch_attempts} attempts · {evidence.expired_offers} expired offers · Observed {stamp(evidence.observed_at)}</p>}
      {result.tools_used.length ? <ul>{result.tools_used.map((tool) => <li key={tool}>{tool}</li>)}</ul> : <p>No tool results available.</p>}
    </details></article>
}
