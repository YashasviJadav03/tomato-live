import { AlertCircle, ArrowRight, Check, CircleDot, LockKeyhole } from 'lucide-react'
import type { ReactNode } from 'react'
import { Link } from 'react-router'
import { message } from '../lib/api'
import { label, orderStages, stamp } from '../lib/format'
import type { Order } from '../lib/types'

export function Badge({ value, tone }: { value: string; tone?: string }) {
  const semantic = ['READY', 'DELIVERED', 'SUCCEEDED', 'NORMAL', 'Online', 'Live', 'BATCHED'].includes(value)
    ? 'green' : ['HIGH', 'CANCELLED', 'EXPIRED', 'Offline'].includes(value) ? 'red'
      : ['PENDING', 'ELEVATED', 'PICKED_UP', 'Reconnecting'].includes(value) ? 'amber' : 'muted'
  return <span className={'badge ' + (tone ?? semantic)}><i />{label(value)}</span>
}
export function ErrorBox({ error }: { error: unknown }) {
  if (!error) return null
  return <div className="error-box" role="alert"><AlertCircle size={16} /><span>{message(error)}</span></div>
}
export function Empty({ title, children }: { title: string; children?: ReactNode }) {
  return <div className="empty"><CircleDot size={20} /><strong>{title}</strong>{children && <p>{children}</p>}</div>
}
export function Loading({ text = 'Loading data' }: { text?: string }) {
  return <div className="skeleton-stack" role="status" aria-label={text}><div /><div /><div /></div>
}
export function Gate({ title, text }: { title: string; text: string }) {
  return <div className="gate"><span className="gate-icon"><LockKeyhole size={21} /></span><h3>{title}</h3><p>{text}</p>
    <Link className="button primary" to="/signin">Sign in <ArrowRight size={15} /></Link></div>
}
export function Timeline({ order }: { order: Order }) {
  const stamps = [order.created_at, order.accepted_at, order.ready_at, order.picked_up_at, order.delivered_at]
  const steps = order.status === 'CANCELLED' ? orderStages.filter((_, index) => !!stamps[index]) : orderStages
  return <ol className="timeline">
    {steps.map((stage, index) => <li key={stage} className={stamps[index] ? 'reached' : ''}>
      <span className="timeline-dot">{stamps[index] && <Check size={12} />}</span>
      <span>{label(stage)}</span><time>{stamp(stamps[index])}</time>
    </li>)}
    {order.status === 'CANCELLED' && <li className="reached cancelled"><span className="timeline-dot" /><span>Cancelled</span><time>{stamp(order.cancelled_at)}</time></li>}
  </ol>
}
