import { createContext, useContext, useState, type ReactNode } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { api } from '../lib/api'
import { center, type Demo, type Identity } from '../lib/types'

interface Session { token: string; actor: Identity; demo: boolean }
interface SessionState {
  session: Session | null; actors: Demo | null
  signIn: (token: string, demo?: boolean) => Promise<Identity>
  makeDemo: () => Promise<Demo>
  signOut: () => void
}
const Context = createContext<SessionState | null>(null)

export function SessionProvider({ children }: { children: ReactNode }) {
  const [session, setSession] = useState<Session | null>(null)
  const [actors, setActors] = useState<Demo | null>(null)
  const cache = useQueryClient()
  async function signIn(token: string, demo = false) {
    const actor = await api<Identity>('/api/auth/me', { token })
    await cache.cancelQueries()
    cache.clear()
    setSession({ token, actor, demo })
    return actor
  }
  async function makeDemo() {
    const result = await api<Demo>('/api/eval/actors', {
      body: { riders: 1, restaurants: 1, customers: 1, near: center, rider_capacity: 2 },
    })
    await signIn(result.customers[0].token, true)
    setActors(result)
    return result
  }
  function signOut() {
    void cache.cancelQueries()
    cache.clear()
    setSession(null)
    setActors(null)
  }
  return <Context.Provider value={{ session, actors, signIn, makeDemo, signOut }}>{children}</Context.Provider>
}

export function useSession() {
  const session = useContext(Context)
  if (!session) throw new Error('SessionProvider is required')
  return session
}
