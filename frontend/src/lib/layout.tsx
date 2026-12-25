import { useState, type ReactNode } from 'react'
import { NavLink, Outlet } from 'react-router'
import { useAuth, useMe } from './auth'
import { humanize } from './format'

type Item = { to: string; label: string; permission: string }
export const navigation: { heading: string; items: Item[] }[] = [
  {
    heading: 'Support',
    items: [
      { to: '/', label: 'Dashboard', permission: 'conversations.handle' },
      { to: '/inbox', label: 'Inbox', permission: 'conversations.handle' },
      { to: '/approvals', label: 'Refund approvals', permission: 'approvals.decide' },
      { to: '/tickets', label: 'Tickets', permission: 'tickets.manage' },
    ],
  },
  {
    heading: 'Manage',
    items: [
      { to: '/knowledge', label: 'Knowledge base', permission: 'knowledge.view' },
      { to: '/analytics', label: 'Analytics', permission: 'analytics.view' },
    ],
  },
  {
    heading: 'Administration',
    items: [
      { to: '/users', label: 'Users and roles', permission: 'org.manage' },
      { to: '/audit', label: 'Audit log', permission: 'audit.view' },
      { to: '/settings', label: 'Settings', permission: 'org.manage' },
    ],
  },
]

export function StaffLayout() {
  const { can, signOut } = useAuth()
  const me = useMe()
  const [open, setOpen] = useState(false)
  return (
    <div className="min-h-dvh lg:grid lg:grid-cols-[15rem_1fr]">
      <a href="#main" className="sr-only focus:not-sr-only focus:absolute focus:z-20 focus:m-2 focus:rounded focus:bg-panel focus:p-2">Skip to content</a>
      <aside className="flex flex-col bg-pine-dark text-[#d5e4dc] lg:sticky lg:top-0 lg:h-dvh">
        <div className="flex items-center justify-between px-4 py-3.5">
          <div className="min-w-0">
            <p className="truncate font-semibold text-white">{me.organization.name}</p>
            <p className="text-xs">Support Desk</p>
          </div>
          <button type="button" className="rounded border border-white/25 px-2 py-1 lg:hidden" aria-expanded={open} onClick={() => setOpen(!open)}>Menu</button>
        </div>
        <nav aria-label="Main" className={`${open ? 'block' : 'hidden'} flex-1 overflow-y-auto px-2 pb-4 lg:block`}>
          {navigation.map(({ heading, items }) => {
            const visible = items.filter((i) => can(i.permission))
            if (!visible.length) return null
            return (
              <div key={heading} className="mt-4">
                <p className="px-2 pb-1 text-xs text-[#9dbbae]">{heading}</p>
                {visible.map((i) => (
                  <NavLink key={i.to} to={i.to} end={i.to === '/'} onClick={() => setOpen(false)}
                    className={({ isActive }) => `block rounded-md px-2 py-1.5 focus-visible:outline-white ${isActive ? 'bg-white/12 font-medium text-white' : 'hover:bg-white/6'}`}>
                    {i.label}
                  </NavLink>
                ))}
              </div>
            )
          })}
        </nav>
        <div className={`${open ? 'flex' : 'hidden'} items-center justify-between gap-2 border-t border-white/10 px-4 py-3 lg:flex`}>
          <div className="min-w-0">
            <p className="truncate text-white">{me.display_name}</p>
            <p className="text-xs">{humanize(me.role)}</p>
          </div>
          <button type="button" onClick={() => void signOut()} className="rounded px-2 py-1 hover:bg-white/10 focus-visible:outline-white">Sign out</button>
        </div>
      </aside>
      <main id="main" className="min-w-0 p-4 lg:p-6"><Outlet /></main>
    </div>
  )
}

export function AuthLayout({ title, intro, children }: { title: string; intro?: ReactNode; children: ReactNode }) {
  return (
    <main className="grid min-h-dvh place-items-center p-4">
      <div className="w-full max-w-sm">
        <p className="mb-6 flex items-center gap-2 font-semibold text-pine"><img src="/icon.svg" alt="" className="size-6" /> Support Desk</p>
        <h1 className="text-xl font-semibold tracking-tight">{title}</h1>
        {intro && <div className="mt-1 text-muted">{intro}</div>}
        <div className="mt-5">{children}</div>
      </div>
    </main>
  )
}
