import { useState } from 'react'
import { Activity, ArrowUpRight, Bike, BookOpen, CircleHelp, ClipboardList, Command, GitBranch, Layers2, LogIn, LogOut, MapPin, Menu, Radar, RadioTower, Store, X } from 'lucide-react'
import { Link, NavLink, Outlet, useNavigate } from 'react-router'
import { useSession } from './session'
import { useRead } from './query'
import { label, shortId } from '../lib/format'
import { message } from '../lib/api'
import type { Role } from '../lib/types'

export const rolePaths: Record<Role, string> = { admin: '/', customer: '/customer', restaurant: '/restaurant', rider: '/rider' }
const routeItems = [
  { role: 'admin', to: '/', title: 'Control center', icon: Radar },
  { role: 'customer', to: '/customer', title: 'Customer tracking', icon: MapPin },
  { role: 'rider', to: '/rider', title: 'Rider portal', icon: Bike },
  { role: 'restaurant', to: '/restaurant', title: 'Restaurant portal', icon: Store },
] as const

export function Brand() {
  return <Link to="/" className="brand" aria-label="Tomato Live home"><span className="brand-mark"><RadioTower size={22} strokeWidth={2.4} /></span>
    <span>tomato<span className="brand-accent">.</span><small>LIVE DISPATCH</small></span></Link>
}

export function Layout() {
  const { session, actors, signIn, signOut } = useSession()
  const ready = useRead<{ status: string }>('/health/ready', { public: true, poll: 20000 })
  const navigate = useNavigate()
  const [menu, setMenu] = useState(false)
  const [notice, setNotice] = useState('')
  const [switching, setSwitching] = useState(false)
  const live = ready.data?.status === 'ready' && !ready.isError
  async function switchActor(role: 'customer' | 'rider' | 'restaurant') {
    const actor = actors?.[({ customer: 'customers', rider: 'riders', restaurant: 'restaurants' } as const)[role]][0]
    if (!actor) return
    setSwitching(true)
    setNotice('')
    try { await signIn(actor.token, true); navigate(rolePaths[role]); setMenu(false) }
    catch (error) { setNotice(message(error)) }
    finally { setSwitching(false) }
  }
  return <div className="shell">
    <a className="skip" href="#content">Skip to content</a>
    <aside id="sidebar" className={'sidebar ' + (menu ? 'open' : '')}>
      <Brand />
      <nav aria-label="Main navigation" onClick={() => setMenu(false)}>
        <p className="nav-label">WORKSPACE</p>
        {routeItems.filter((item) => !session || item.role === 'admin' || session.actor.role === item.role || session.demo).map(({ to, title, icon: Icon }) =>
          <NavLink key={to} to={to} end={to === '/'}><Icon size={17} /><span>{title}</span></NavLink>)}
        <p className="nav-label">RESOURCES</p>
        <NavLink to="/engineering"><GitBranch size={17} /><span>Engineering</span></NavLink>
        <a href="/docs" target="_blank" rel="noreferrer"><BookOpen size={17} /><span>API documentation</span><ArrowUpRight size={13} className="external" /></a>
        <NavLink to="/demo"><Layers2 size={17} /><span>Synthetic demo</span></NavLink>
      </nav>
      {actors && session?.demo && <div className="side-demo">
        <label htmlFor="demo-role">Synthetic identity</label>
        <select id="demo-role" value={session.actor.role} disabled={switching} onChange={(event) => void switchActor(event.target.value as 'customer' | 'rider' | 'restaurant')}>
          <option value="customer">Customer</option><option value="rider">Rider</option><option value="restaurant">Restaurant</option>
        </select>
        {notice && <p role="alert">{notice}</p>}
      </div>}
      <div className="side-foot"><div className="side-health"><span className={'health-dot ' + (live ? 'up' : '')} /><span>{live ? 'API operational' : ready.isPending ? 'Checking API…' : 'API unavailable'}</span></div>
        <span className="side-sub">Live service readiness</span></div>
    </aside>
    {menu && <button className="mobile-overlay" aria-label="Close navigation" onClick={() => setMenu(false)} />}
    <div className="workspace">
      <header className="topbar">
        <div className="breadcrumbs"><button className="icon-button mobile-menu" aria-label={menu ? 'Close navigation' : 'Open navigation'}
          aria-controls="sidebar" aria-expanded={menu} onClick={() => setMenu(!menu)}>{menu ? <X size={20} /> : <Menu size={20} />}</button><Command size={15} className="crumb-icon" /><span>Workspace</span><span className="divider">/</span><strong>Tomato Live</strong></div>
        <div className="top-actions"><span className={'top-health ' + (live ? 'up' : '')}><Activity size={14} />{live ? 'Systems operational' : ready.isPending ? 'Checking readiness' : 'Service unavailable'}</span>
          {session ? <><span className="identity" title={session.actor.id}><span>{session.actor.role.slice(0, 1).toUpperCase()}</span><span>{label(session.actor.role)} <small>{shortId(session.actor.id)}</small></span></span>
            <button className="icon-button" type="button" aria-label="Sign out" onClick={() => { signOut(); navigate('/') }}><LogOut size={16} /></button></>
            : <Link className="button quietly" to="/signin"><LogIn size={15} /> Sign in</Link>}
        </div>
      </header>
      <main id="content" tabIndex={-1}><Outlet /></main>
      <footer className="footer"><span><RadioTower size={14} /> Tomato Live</span><span><CircleHelp size={14} /> <Link to="/engineering">Engineering notes</Link><ClipboardList size={14} /> <a href="/docs">API reference</a></span></footer>
    </div>
  </div>
}
