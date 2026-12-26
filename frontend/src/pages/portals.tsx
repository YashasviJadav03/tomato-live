import { useMemo, useState } from 'react'
import { Bike, Clock3, MapPin, MoveUpRight, Route, Store } from 'lucide-react'
import { useMutation } from '@tanstack/react-query'
import { useRead, queryClient } from '../app/query'
import { useSession } from '../app/session'
import { MapPanel } from '../components/map-panel'
import { Badge, Empty, ErrorBox, Loading } from '../components/ui'
import { api } from '../lib/api'
import { countdown, etaText, km, label, money, shortId, stamp } from '../lib/format'
import { useClock } from '../lib/use-clock'
import { center, type OrderPage, type RiderPanel, type RoutePlan, type Status } from '../lib/types'

function useTransition() {
  const { session } = useSession()
  return useMutation({
    mutationFn: ({ id, status }: { id: string; status: Status }) => api('/api/orders/' + id + '/status', { token: session?.token, body: { status } }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: [session?.actor.id] }),
  })
}

export function Restaurant() {
  const { session } = useSession()
  const [offset, setOffset] = useState(0)
  const list = useRead<OrderPage>('/api/console/orders?limit=25&offset=' + offset, { poll: 12000 })
  const mutation = useTransition()
  return <div className="page portal-page"><div className="page-heading"><div><span className="eyebrow"><Store size={15} /> RESTAURANT WORKSPACE</span>
    <h1>{session?.actor.restaurant_name ?? 'Restaurant portal'}</h1><p>Manage incoming orders, preparation and pickup.</p></div></div>
    <ErrorBox error={list.error || mutation.error} />
    <section className="panel"><div className="panel-head"><div><h2>Kitchen queue</h2><p>{list.data?.items.length ?? 0} {list.data?.items.length === 1 ? 'order' : 'orders'} on this page</p></div></div>
      {list.isPending ? <Loading /> : !list.data?.items.length ? <Empty title="No orders yet">New orders will appear here.</Empty> :
        <ul className="portal-list">{list.data.items.map((order) => <li key={order.id}>
          <div><strong>#{shortId(order.id)}</strong><small>{money(order.total, order.currency)} · {stamp(order.created_at)}</small></div>
          <div className="portal-badges"><Badge value={order.status} /><Badge value={order.payment_status} /></div>
          <div className="portal-action">{order.status === 'PLACED' ?
            <><button className="button primary" disabled={mutation.isPending || order.payment_status !== 'SUCCEEDED'}
              onClick={() => mutation.mutate({ id: order.id, status: 'ACCEPTED' })}>Accept order</button>
            {order.payment_status === 'PENDING' && <small>Waiting for verified payment</small>}</> :
            order.status === 'ACCEPTED' ? <button className="button primary" disabled={mutation.isPending}
              onClick={() => mutation.mutate({ id: order.id, status: 'READY' })}>Mark ready</button> :
              <span className="muted">{order.status === 'READY' ? 'Awaiting pickup' : label(order.status)}</span>}</div>
        </li>)}</ul>}
      {(offset > 0 || list.data?.more) && <div className="pager"><button className="button" disabled={!offset} onClick={() => setOffset(offset - 25)}>Previous</button><button className="button" disabled={!list.data?.more} onClick={() => setOffset(offset + 25)}>Next</button></div>}
    </section>
  </div>
}

export function RiderPortal() {
  const { session } = useSession()
  const rider = session?.actor.id
  const now = useClock()
  const panel = useRead<RiderPanel>('/api/console/rider', { poll: 6500 })
  const offers = useRead<{ offers: { offer_id: string; order_id: string }[] }>('/api/riders/' + rider + '/offers', { enabled: !!rider, poll: 6500 })
  const orders = useRead<OrderPage>('/api/console/orders?limit=30', { poll: 10000 })
  const plan = useRead<RoutePlan>('/api/riders/' + rider + '/route', { enabled: !!rider, poll: 12000 })
  const [lat, setLat] = useState(center.lat)
  const [lng, setLng] = useState(center.lng)
  const refresh = () => queryClient.invalidateQueries({ queryKey: [session?.actor.id] })
  const accept = useMutation({ mutationFn: (id: string) => api('/api/riders/' + rider + '/offers/' + id + '/accept', { token: session?.token, body: null }), onSuccess: refresh, onError: refresh })
  const position = useMutation({ mutationFn: () => api<{ accepted: boolean }>('/api/riders/' + rider + '/location',
    { token: session?.token, body: { lat, lng } }), onSuccess: refresh })
  const transition = useTransition()
  const busy = accept.isPending || transition.isPending
  const observed = panel.data ? now + Date.parse(panel.data.observed_at) - panel.dataUpdatedAt : now
  const permitted = new Set(offers.data?.offers.map((offer) => offer.offer_id))
  const available = panel.data?.offers.filter((offer) => offers.data ? permitted.has(offer.id) : true) ?? []
  const current = panel.data?.rider
  return <div className="page portal-page"><div className="page-heading"><div><span className="eyebrow"><Bike size={15} /> RIDER WORKSPACE</span>
    <h1>Rider portal</h1><p>Manage delivery offers and your assigned route.</p></div>{current && <Badge value={current.online ? 'Online' : 'Offline'} />}</div>
    <div className="rider-metrics"><section className="panel metric"><div><Bike size={16} /> Occupied capacity</div><strong>{current ? current.occupied + ' / ' + current.capacity : '—'}</strong><small>Assignments and pending reservations</small></section>
      <section className="panel metric"><div><Clock3 size={16} /> Last location</div><strong>{stamp(current?.seen_at)}</strong><small>{current?.online ? session?.demo ? 'Fresh synthetic position' : 'Fresh reported position' : 'Location unavailable or stale'}</small></section></div>
    <ErrorBox error={accept.error || transition.error || panel.error || offers.error || orders.error} />
    <div className="rider-grid"><div>
      <section className="panel"><div className="panel-head"><div><h2>Available offers</h2><p>Deadlines from the server</p></div></div>
        {panel.isPending ? <Loading /> : available.length ? <ul className="portal-list">{available.map((offer) => {
          const remaining = countdown(offer.expires_at, observed)
          return <li key={offer.id}><div><strong>#{shortId(offer.order_id)}</strong><small>Deadline {stamp(offer.expires_at)}</small></div>
            <span className={remaining < 8 ? 'urgent' : ''}>{remaining ? remaining + 's' : 'Deadline reached'}</span>
            <button className="button primary" disabled={busy} onClick={() => accept.mutate(offer.id)}>Accept offer</button></li>
        })}</ul> : <Empty title="No active offers" />}</section>
      <section className="panel"><div className="panel-head"><div><h2>Assigned orders</h2><p>Pickup and delivery actions</p></div></div>
        {orders.isPending ? <Loading /> : orders.data?.items.length ? <ul className="portal-list">{orders.data.items.map((order) =>
          <li key={order.id}><div><strong>#{shortId(order.id)}</strong><small>{order.restaurant_name}</small></div><Badge value={order.status} />
            {(order.status === 'READY' || order.status === 'PICKED_UP') && <button className="button primary" disabled={busy} onClick={() =>
              transition.mutate({ id: order.id, status: order.status === 'READY' ? 'PICKED_UP' : 'DELIVERED' })}>
              {order.status === 'READY' ? 'Confirm pickup' : 'Complete delivery'}</button>}</li>)}</ul> : <Empty title="No assignments" />}</section>
      {session?.demo && <section className="panel"><div className="panel-head"><div><h2><MapPin size={17} /> Synthetic movement</h2><p>Send a manually entered test location.</p></div></div>
        <form className="form gps-form" onSubmit={(event) => { event.preventDefault(); position.mutate() }}>
          <label>Latitude<input type="number" step="any" required min="-90" max="90" value={lat} onChange={(event) => setLat(event.target.valueAsNumber)} /></label>
          <label>Longitude<input type="number" step="any" required min="-180" max="180" value={lng} onChange={(event) => setLng(event.target.valueAsNumber)} /></label>
          <button className="button" type="submit" disabled={position.isPending}><MoveUpRight size={15} /> Send synthetic GPS</button>
          {position.data && <span role="status">{position.data.accepted ? 'Synthetic position recorded' : 'Position was not accepted'}</span>}
          <ErrorBox error={position.error} />
        </form>
      </section>}
    </div><section className="panel route-plan"><div className="panel-head"><div><h2><Route size={18} /> Route plan</h2><p>Planner estimates and stop sequence</p></div></div>
      <ErrorBox error={plan.error} />{plan.isPending ? <Loading /> : plan.data && <RouteResult plan={plan.data} />}
    </section></div>
  </div>
}

export function RouteResult({ plan }: { plan: RoutePlan }) {
  const saved = plan.distance_saved_meters
  const baseline = plan.baseline_distance_meters
  const percentage = saved != null && baseline && baseline > 0 ? (100 * saved / baseline).toFixed(1) + '%' : '—'
  const points = useMemo(() => plan.stops.map((stop) => stop.coordinates), [plan.stops])
  return <div className="route-result"><Badge value={plan.classification} /><p className="muted">{label(plan.reason)}</p>
    {plan.stops.length > 0 && <><dl className="stat-list"><div><dt>Sequential baseline</dt><dd>{km(baseline)}</dd></div>
      <div><dt>Planned distance</dt><dd>{km(plan.total_distance_meters)}</dd></div><div><dt>Estimated savings</dt><dd>{km(saved)} · {percentage}</dd></div></dl>
      <MapPanel markers={plan.stops.map((stop, index) => ({ ...stop.coordinates, id: stop.order_id + stop.kind,
        kind: stop.kind === 'PICKUP' ? 'pickup' : 'delivery', name: (index + 1) + '. ' + label(stop.kind) }))}
        lines={[{ points, selected: true }]} fit={points} title="Planned stops" />
      <ol className="decision-list">{plan.stops.map((stop) => <li key={stop.order_id + stop.kind}><div><strong>{label(stop.kind)} #{shortId(stop.order_id)}</strong><span>{etaText(stop.arrival_seconds)}</span></div></li>)}</ol></>}
    {Object.entries(plan.additional_delay_seconds).map(([id, seconds]) => <p key={id} className="muted">Order #{shortId(id)} delay: {seconds} s</p>)}
  </div>
}
