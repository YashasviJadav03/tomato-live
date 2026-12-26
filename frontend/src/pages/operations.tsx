import { useMemo, useState } from 'react'
import { Activity, ArrowDownRight, ArrowRight, Bike, ClipboardList, Clock3, Filter, Gauge, Layers2, MapPin, Radio, RefreshCw, Route, Search, Store, Zap } from 'lucide-react'
import { Link, useSearchParams } from 'react-router'
import { useSession } from '../app/session'
import { useRead } from '../app/query'
import { Badge, Empty, ErrorBox, Gate, Loading, Timeline } from '../components/ui'
import { MapPanel } from '../components/map-panel'
import type { MapLine, MapMark } from '../components/city-map'
import { countdown, km, label, shortId, stamp } from '../lib/format'
import { center, type Inspection, type OrderPage, type Overview, type Point, type Pressure, type Status } from '../lib/types'
import { useClock } from '../lib/use-clock'

const statuses: Status[] = ['PLACED', 'ACCEPTED', 'READY', 'PICKED_UP', 'DELIVERED', 'CANCELLED']
const metrics = [
  ['Active orders', 'active_orders', ClipboardList], ['Available riders', 'available_riders', Bike],
  ['Offline riders', 'offline_riders', Radio], ['Occupied slots', 'occupied_slots', Layers2],
  ['Queued jobs', 'pending_jobs', Clock3], ['Pending offers', 'pending_offers', Zap],
] as const

export function Operations() {
  const { session } = useSession()
  const admin = session?.actor.role === 'admin'
  const [params, setParams] = useSearchParams()
  const orderId = params.get('order') ?? ''
  const [status, setStatus] = useState('')
  const [query, setQuery] = useState('')
  const [online, setOnline] = useState('')
  const [offset, setOffset] = useState(0)
  const [focus, setFocus] = useState<Point | null>(null)
  const overview = useRead<Overview>('/api/console/overview?limit=80' + (online ? '&online=' + online : ''), { enabled: admin, poll: 12000 })
  const pressure = useRead<Pressure>('/api/admin/dispatch/pressure?lat=' + center.lat + '&lng=' + center.lng, { enabled: admin, poll: 20000 })
  const orders = useRead<OrderPage>('/api/console/orders?limit=25&offset=' + offset + (status ? '&status=' + status : ''), { enabled: admin, poll: 12000 })
  const selected = useRead<Inspection>('/api/console/dispatch/' + encodeURIComponent(orderId), { enabled: admin && !!orderId, poll: 5000 })
  const now = useClock()
  const shown = orders.data?.items.filter((order) => (order.id + ' ' + order.restaurant_name).toLowerCase().includes(query.trim().toLowerCase())) ?? []
  const riders = overview.data?.riders
  const markers = useMemo(() => {
    const result: MapMark[] = []
    for (const rider of riders ?? []) if (rider.location) {
      const point = rider.location
      result.push({ ...point, id: rider.id, name: 'Rider ' + shortId(rider.id), kind: 'rider', select: () => setFocus({ ...point }) })
    }
    const pickups = new Set<string>()
    for (const order of orders.data?.items ?? []) if (order.pickup_location && !pickups.has(order.restaurant_id)) {
      pickups.add(order.restaurant_id)
      const point = order.pickup_location
      result.push({ ...point, id: order.restaurant_id, name: order.restaurant_name ?? 'Pickup', kind: 'pickup', select: () => setFocus({ ...point }) })
    }
    if (selected.data?.pickup_location) {
      const point = selected.data.pickup_location
      result.push({ ...point, id: selected.data.order.id, name: 'Order #' + shortId(selected.data.order.id) + ' pickup', kind: 'order', select: () => setFocus({ ...point }) })
    }
    return result
  }, [riders, orders.data, selected.data])
  const lines = useMemo(() => {
    const order = selected.data
    const result: MapLine[] = []
    if (order?.pickup_location) {
      const rider = riders?.find((item) => item.id === order.assignment?.rider_id)?.location
      if (rider) result.push({ points: [rider, order.pickup_location], selected: true })
    }
    return result
  }, [riders, selected.data])
  const refetch = () => { void overview.refetch(); void orders.refetch(); void pressure.refetch() }
  return <div className="page operations">
    <div className="page-heading"><div><span className="eyebrow"><span className="pulse" /> DISPATCH WORKSPACE</span><h1>Control Center</h1>
      <p>Track delivery activity, rider capacity and dispatch decisions.</p></div>
      {admin ? <button className="button" type="button" onClick={refetch} disabled={overview.isFetching || pressure.isFetching || orders.isFetching}><RefreshCw size={16} /> Refresh</button>
        : <Link className="button primary" to="/demo">Explore demo <ArrowRight size={16} /></Link>}
    </div>
    <div className="metric-grid">
      {metrics.map(([title, key, Icon]) => <section className={'metric panel ' + key} key={key}><div><Icon size={16} /><span>{title}</span></div>
        <strong>{admin ? overview.data?.[key] ?? '—' : '—'}</strong>
        <small>{admin ? overview.isError ? 'Refresh needed' : 'Live database' : 'Operator access'}</small></section>)}
    </div>
    <ErrorBox error={overview.error || pressure.error || orders.error} />
    <div className="ops-grid">
      <div className="ops-main">
        <section className="panel map-module">
          <div className="panel-head"><div><h2><MapPin size={18} /> City map</h2><p>Ahmedabad dispatch area</p></div>
            <span className="chip"><span className="health-dot up" /> {admin ? 'Dispatch feed' : 'Public map'}</span></div>
          <MapPanel markers={markers} lines={lines} focus={focus} />
          <div className="map-foot"><span>{admin ? (markers.length + ' mapped points') : 'Operator sign-in unlocks live positions'}</span>
            <span>{admin && overview.data ? 'Refreshed ' + stamp(overview.data.observed_at) : 'OpenStreetMap data'}</span></div>
        </section>
        <section className="panel orders-module">
          <div className="panel-head"><div><h2><ClipboardList size={18} /> Orders</h2><p>{admin ? 'Select an order to inspect dispatch' : 'Operator access required'}</p></div>
            {admin && <div className="filters"><label className="input-icon"><Search size={15} /><input aria-label="Search orders on this page" placeholder="Search current page" value={query} onChange={(e) => setQuery(e.target.value)} /></label>
              <label className="input-icon"><Filter size={15} /><select aria-label="Order status" value={status} onChange={(e) => { setStatus(e.target.value); setOffset(0) }}><option value="">All statuses</option>{statuses.map((value) => <option key={value} value={value}>{label(value)}</option>)}</select></label></div>}</div>
          {admin && (orders.isPending ? <Loading /> : shown.length === 0 ? <Empty title="No matching orders" /> :
            <ul className="record-list">{shown.map((order) => <li key={order.id}><button className={order.id === orderId ? 'selected' : ''} type="button" onClick={() => {
              setParams({ order: order.id }); if (order.pickup_location) setFocus({ ...order.pickup_location })
            }}><span><strong>#{shortId(order.id)}</strong><small>{order.restaurant_name}</small></span><Badge value={order.status} /><time>{stamp(order.updated_at)}</time><ArrowRight size={15} /></button></li>)}</ul>)}
          {admin && (offset > 0 || orders.data?.more) && <div className="pager"><button className="button" disabled={!offset} onClick={() => setOffset(offset - 25)}>Previous</button><button className="button" disabled={!orders.data?.more} onClick={() => setOffset(offset + 25)}>Next</button></div>}
        </section>
      </div>
      <aside className="ops-aside">
        <section className="panel pressure"><div className="panel-head"><div><h2><Gauge size={18} /> Dispatch pressure</h2><p>Ahmedabad search area</p></div><Badge value={pressure.data?.surge_level ?? 'Restricted'} /></div>
          <dl className="stat-list"><div><dt>Waiting demand</dt><dd>{pressure.data?.waiting_orders ?? '—'}</dd></div>
            <div><dt>Available slots</dt><dd>{pressure.data?.available_slots ?? '—'}</dd></div>
            <div><dt>Search radius</dt><dd>{km(pressure.data?.effective_radius_meters)}</dd></div>
            <div><dt>Retry interval</dt><dd>{pressure.data ? pressure.data.retry_seconds + ' s' : '—'}</dd></div></dl>
        </section>
        <section className="panel inspector"><div className="panel-head"><div><h2><Activity size={18} /> Dispatch inspector</h2><p>Offer decisions and order activity</p></div><Route size={17} /></div>
          {!admin ? <Gate title="Operator access required" text="Sign in to view real orders, rider positions and the dispatch event history." /> :
            orderId ? <DispatchInspector id={orderId} now={now} /> : <Empty title="No order selected">Select an order to see offers, deadlines and assignment activity.</Empty>}
        </section>
        {admin && <section className="panel"><div className="panel-head"><div><h2><Bike size={18} /> Rider presence</h2><p>Most recent 80 riders</p></div>
          <select className="compact-select" aria-label="Rider presence" value={online} onChange={(e) => setOnline(e.target.value)}><option value="">All</option><option value="true">Online</option><option value="false">Offline</option></select></div>
          {riders?.length ? <ul className="rider-list">{riders.map((rider) => <li key={rider.id}>
            <button disabled={!rider.location} onClick={() => rider.location && setFocus({ ...rider.location })}><Bike size={15} /> {shortId(rider.id)}</button><Badge value={rider.online ? 'Online' : 'Offline'} /><span>{rider.occupied}/{rider.capacity}</span>
          </li>)}</ul> : <Empty title="No riders in this view" />}
        </section>}
      </aside>
    </div>
    {!session && <div className="entry-grid">
      {[[MapPin, 'Customer tracking', '/customer'], [Bike, 'Rider portal', '/rider'], [Store, 'Restaurant portal', '/restaurant']].map(([Icon, title, path]) => {
        const EntryIcon = Icon as typeof Bike
        return <Link className="panel entry" to={String(path)} key={String(path)}><EntryIcon size={19} /><strong>{String(title)}</strong><ArrowDownRight size={17} /></Link>
      })}
    </div>}
  </div>
}

function DispatchInspector({ id, now }: { id: string; now: number }) {
  const data = useRead<Inspection>('/api/console/dispatch/' + encodeURIComponent(id), { poll: 5000 })
  const delay = useRead<{ reason: string; confirmed_delay: boolean }>('/api/admin/orders/' + encodeURIComponent(id) + '/delay', { poll: 15000 })
  if (data.isPending) return <Loading />
  if (!data.data) return <ErrorBox error={data.error} />
  const detail = data.data
  const adjusted = now + Date.parse(detail.observed_at) - data.dataUpdatedAt
  return <div className="inspect-body"><ErrorBox error={data.error} />
    <div className="inline-title"><strong>#{shortId(id)}</strong><Badge value={detail.order.status} /></div>
    <dl className="stat-list compact"><div><dt>Ready</dt><dd>{stamp(detail.order.ready_at)}</dd></div>
      <div><dt>Assignment</dt><dd>{detail.assignment ? shortId(detail.assignment.rider_id) : 'Unassigned'}</dd></div>
      <div><dt>Queue state</dt><dd>{detail.job_state ? label(detail.job_state) + ' · ' + detail.attempts + (detail.attempts === 1 ? ' attempt' : ' attempts') : '—'}</dd></div>
      <div><dt>Delay classification</dt><dd>{delay.data ? <Badge value={label(delay.data.reason)} tone={delay.data.confirmed_delay ? 'amber' : 'muted'} /> : '—'}</dd></div></dl>
    <h3>Recent offers</h3>
    {detail.offers.length === 0 ? <p className="muted">No offers issued.</p> : <ul className="decision-list">{detail.offers.map((offer) => <li key={offer.id}>
      <div><strong>Rider {shortId(offer.rider_id)}</strong><Badge value={offer.status} /></div>
      <small>{stamp(offer.created_at)} → {stamp(offer.expires_at)}{offer.status === 'PENDING' ? ' · ' + countdown(offer.expires_at, adjusted) + 's' : ''}</small>
      {offer.resolution_reason && <small>{label(offer.resolution_reason)}</small>}
    </li>)}</ul>}
    <h3>Decision timeline</h3>
    {detail.events.length === 0 ? <p className="muted">No persisted activity.</p> : <ol className="decision-list decision-events">{[...detail.events].reverse().map((event) => <li key={event.version}>
      <div><strong>{label(event.kind.replace(/^dispatch\./, ''))}</strong><time>{stamp(event.occurred_at)}</time></div>
      {(event.reason || event.replacement || event.distance_meters != null) && <small>{[event.reason ? label(event.reason) : '', event.replacement ? 'Replacement' : '', event.distance_meters != null ? km(event.distance_meters) : ''].filter(Boolean).join(' · ')}</small>}
    </li>)}</ol>}
    <Timeline order={detail.order} />
  </div>
}
