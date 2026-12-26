import { useState, type FormEvent } from 'react'
import { ArrowRight, Bike, FlaskConical, KeyRound, MapPin, Store } from 'lucide-react'
import { useMutation } from '@tanstack/react-query'
import { Link, useNavigate } from 'react-router'
import { useSession } from '../app/session'
import { rolePaths } from '../app/layout'
import { api } from '../lib/api'
import { ErrorBox, Gate } from '../components/ui'
import type { Role } from '../lib/types'

export function Protect({ role, children }: { role: Role; children: React.ReactNode }) {
  const { session } = useSession()
  return session?.actor.role === role ? children : <div className="page narrow">
    <Gate title={role.charAt(0).toUpperCase() + role.slice(1) + ' access required'}
      text={session ? 'Switch to the role for this workspace.' : 'Sign in with the account for this workspace.'} />
    <Link className="button" to="/demo"><FlaskConical size={16} /> Synthetic demo</Link>
  </div>
}

export function SignIn() {
  const { signIn } = useSession()
  const navigate = useNavigate()
  const [tokenMode, setTokenMode] = useState(false)
  const mutation = useMutation({
    mutationFn: async (form: FormData) => {
      const token = tokenMode ? String(form.get('token')).trim() : (await api<{ access_token: string }>('/api/auth/login', {
        body: { email: form.get('email'), password: form.get('password') },
      })).access_token
      return signIn(token)
    },
    onSuccess: (actor) => navigate(rolePaths[actor.role], { replace: true }),
  })
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    mutation.mutate(new FormData(event.currentTarget))
  }
  return <div className="page narrow"><section className="panel form-panel">
    <span className="gate-icon"><KeyRound size={22} /></span><h1>Sign in</h1><p className="muted">Access your Tomato Live workspace.</p>
    <div className="segmented" aria-label="Sign-in method">
      <button type="button" aria-pressed={!tokenMode} onClick={() => { mutation.reset(); setTokenMode(false) }}>Email</button>
      <button type="button" aria-pressed={tokenMode} onClick={() => { mutation.reset(); setTokenMode(true) }}>Bearer token</button>
    </div>
    <form onSubmit={submit} className="form">
      {tokenMode ? <label>Bearer token<input name="token" type="password" autoComplete="off" required /></label> :
        <><label>Email address<input name="email" type="email" autoComplete="username" required /></label>
          <label>Password<input name="password" type="password" autoComplete="current-password" required /></label></>}
      <ErrorBox error={mutation.error} />
      <button className="button primary" disabled={mutation.isPending}>{mutation.isPending ? 'Signing in…' : 'Continue'} <ArrowRight size={16} /></button>
    </form>
    <Link className="text-link" to="/demo">Try with synthetic identities</Link>
  </section></div>
}

export function DemoPage() {
  const { makeDemo, actors } = useSession()
  const navigate = useNavigate()
  const mutation = useMutation({ mutationFn: makeDemo, onSuccess: () => navigate('/customer') })
  return <div className="page demo-page"><div className="page-heading"><div><span className="eyebrow"><FlaskConical size={14} /> EVALUATION WORKSPACE</span>
    <h1>Synthetic demo</h1><p>Try the real order workflow with a dedicated customer, restaurant and rider.</p></div></div>
    <section className="panel demo-layout">
      <div className="demo-roles">{[[MapPin, 'Customer', 'Create a synthetic order and track it.'], [Store, 'Restaurant', 'Accept paid orders and mark them ready.'], [Bike, 'Rider', 'Send synthetic GPS, accept and deliver.']].map(([Icon, title, copy]) => {
        const RoleIcon = Icon as typeof MapPin
        return <div key={String(title)}><RoleIcon size={20} /><strong>{String(title)}</strong><p>{String(copy)}</p></div>
      })}</div>
      <div className="notice">Use the local payment command in the setup guide after creating the order. The browser keeps the webhook secret out of the demo.</div>
      <ErrorBox error={mutation.error} />
      <button type="button" className="button primary" disabled={mutation.isPending} onClick={() => mutation.mutate()}>
        {mutation.isPending ? 'Provisioning…' : actors ? 'Create fresh synthetic identities' : 'Start synthetic demo'} <ArrowRight size={16} />
      </button>
    </section>
  </div>
}
