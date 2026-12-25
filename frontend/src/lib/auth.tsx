import { useQueryClient } from '@tanstack/react-query'
import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from 'react'
import { api, refreshSession, setAccessToken, setSignedOutHandler } from './api'

export type Workspace = { id: string; name: string }
export type Me = {
  id: string
  email: string
  display_name: string
  role: 'customer' | 'agent' | 'manager' | 'admin'
  permissions: string[]
  organization: { name: string; slug: string }
  workspaces: Workspace[]
}

type Auth = {
  me: Me | null
  loading: boolean
  can: (permission: string) => boolean
  start: (accessToken: string) => Promise<void>
  signOut: () => Promise<void>
}

const Context = createContext<Auth | null>(null)

export function AuthProvider({ children }: { children: ReactNode }) {
  const [me, setMe] = useState<Me | null>(null)
  const [loading, setLoading] = useState(true)
  const cache = useQueryClient()

  const clear = useCallback(() => {
    setAccessToken(null)
    setMe(null)
    cache.clear()
  }, [cache])

  useEffect(() => {
    setSignedOutHandler(clear)
    let active = true
    void (async () => {
      try {
        if (await refreshSession()) {
          const profile = await api<Me>('/me')
          if (active) setMe(profile)
        }
      } catch {
        // Not signed in, or the server is unreachable. The login page covers both.
      } finally {
        if (active) setLoading(false)
      }
    })()
    return () => { active = false }
  }, [clear])

  const value = useMemo<Auth>(() => ({
    me,
    loading,
    can: (permission) => me?.permissions.includes(permission) ?? false,
    start: async (token) => {
      cache.clear()
      setAccessToken(token)
      setMe(await api<Me>('/me'))
    },
    signOut: async () => {
      await fetch('/api/v1/auth/logout', { method: 'POST' }).catch(() => {})
      clear()
    },
  }), [me, loading, cache, clear])

  return <Context value={value}>{children}</Context>
}

export function useAuth(): Auth {
  const value = useContext(Context)
  if (!value) throw new Error('useAuth needs AuthProvider')
  return value
}

export function useMe(): Me {
  const { me } = useAuth()
  if (!me) throw new Error('useMe needs a signed-in user')
  return me
}
