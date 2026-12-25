import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Fragment, useState, type FormEvent } from 'react'
import { api, query, type Page } from '../lib/api'
import { useAuth, useMe, type Workspace } from '../lib/auth'
import { formatDateTime, humanize } from '../lib/format'
import { Badge, Button, Dialog, Empty, ErrorNotice, Input, Loading, Notice, PageHeader, Panel, Select, Table, type Tone } from '../lib/ui'

type User = { id: string; email: string; display_name: string; role: string; is_active: boolean; last_login_at: string | null; workspace_ids: string[] }
type Invitation = { id: string; email: string; role: string; expires_at: string }
const roles = ['agent', 'manager', 'admin']

const useWorkspaces = () =>
  useQuery({ queryKey: ['workspaces'], queryFn: () => api<{ items: Workspace[] }>('/workspaces') })

export function UsersPage() {
  const me = useMe()
  const cache = useQueryClient()
  const [kind, setKind] = useState<'staff' | 'customer'>('staff')
  const [inviting, setInviting] = useState(false)
  const users = useInfiniteQuery({
    queryKey: ['users', kind],
    queryFn: ({ pageParam }) => api<Page<User>>(`/users${query({ kind, cursor: pageParam })}`),
    initialPageParam: '',
    getNextPageParam: (last) => last.next_cursor,
  })
  const invites = useQuery({ queryKey: ['invitations'], queryFn: () => api<{ items: Invitation[] }>('/invitations') })
  const workspaces = useWorkspaces()
  const change = useMutation({
    mutationFn: ({ id, ...body }: { id: string; role?: string; is_active?: boolean }) =>
      api(`/users/${id}`, { method: 'PATCH', body }),
    onSettled: () => cache.invalidateQueries({ queryKey: ['users'] }),
  })
  const withdraw = useMutation({
    mutationFn: (id: string) => api(`/invitations/${id}`, { method: 'DELETE' }),
    onSettled: () => cache.invalidateQueries({ queryKey: ['invitations'] }),
  })
  const names = new Map(workspaces.data?.items.map((w) => [w.id, w.name]))
  const rows = users.data?.pages.flatMap((p) => p.items) ?? []

  return (
    <>
      <PageHeader title="Users and roles" description="Changes apply immediately. Deactivating someone signs them out everywhere."
        actions={<Button onClick={() => setInviting(true)}>Invite a colleague</Button>} />
      <div className="space-y-4">
        <ErrorNotice error={change.error ?? users.error} />
        <Panel flush title={kind === 'staff' ? 'Team' : 'Customers'} actions={
          <Select label="Show" hideLabel value={kind} onChange={(e) => setKind(e.target.value as 'staff' | 'customer')}>
            <option value="staff">Team</option><option value="customer">Customers</option>
          </Select>}>
          {users.isPending ? <Loading /> : rows.length === 0 ? <Empty title="Nobody here yet" /> : (
            <Table label="Users" head={['Name', 'Role', 'Workspaces', 'Last sign-in', 'Status', '']}>
              {rows.map((u) => (
                <tr key={u.id}>
                  <td><span className="font-medium">{u.display_name}</span><br /><span className="text-muted">{u.email}</span></td>
                  <td>{kind === 'customer' || u.id === me.id ? humanize(u.role) : (
                    <Select label={`Role for ${u.display_name}`} hideLabel value={u.role} disabled={change.isPending}
                      onChange={(e) => change.mutate({ id: u.id, role: e.target.value })}>
                      {roles.map((r) => <option key={r} value={r}>{humanize(r)}</option>)}
                    </Select>)}</td>
                  <td>{u.role === 'admin' ? 'All' : u.workspace_ids.map((w) => names.get(w)).filter(Boolean).join(', ') || '–'}</td>
                  <td className="whitespace-nowrap">{formatDateTime(u.last_login_at)}</td>
                  <td><Badge tone={u.is_active ? 'good' : 'neutral'}>{u.is_active ? 'Active' : 'Inactive'}</Badge></td>
                  <td className="text-right">{u.id !== me.id && (
                    <Button variant={u.is_active ? 'danger' : 'secondary'} disabled={change.isPending}
                      onClick={() => change.mutate({ id: u.id, is_active: !u.is_active })}>
                      {u.is_active ? 'Deactivate' : 'Reactivate'}
                    </Button>)}</td>
                </tr>
              ))}
            </Table>
          )}
          {users.hasNextPage && <div className="border-t border-line p-3 text-center"><Button variant="quiet" busy={users.isFetchingNextPage} onClick={() => void users.fetchNextPage()}>Load more</Button></div>}
        </Panel>
        {!!invites.data?.items.length && (
          <Panel flush title="Waiting to join">
            <Table label="Invitations" head={['Email', 'Role', 'Expires', '']}>
              {invites.data.items.map((i) => (
                <tr key={i.id}><td>{i.email}</td><td>{humanize(i.role)}</td><td>{formatDateTime(i.expires_at)}</td>
                  <td className="text-right"><Button variant="secondary" onClick={() => withdraw.mutate(i.id)}>Withdraw</Button></td></tr>
              ))}
            </Table>
          </Panel>
        )}
      </div>
      <Dialog open={inviting} title="Invite a colleague" onClose={() => setInviting(false)}>
        <InviteForm workspaces={workspaces.data?.items ?? []} onDone={() => { setInviting(false); void cache.invalidateQueries({ queryKey: ['invitations'] }) }} />
      </Dialog>
    </>
  )
}

function InviteForm({ workspaces, onDone }: { workspaces: Workspace[]; onDone: () => void }) {
  const send = useMutation({ mutationFn: (body: object) => api('/invitations', { method: 'POST', body }), onSuccess: onDone })
  const submit = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault()
    send.mutate(Object.fromEntries(new FormData(e.currentTarget)))
  }
  return (
    <form onSubmit={submit} className="space-y-4">
      <ErrorNotice error={send.error} />
      <Input label="Email" name="email" type="email" required />
      <Select label="Role" name="role" defaultValue="agent">{roles.map((r) => <option key={r} value={r}>{humanize(r)}</option>)}</Select>
      <Select label="Workspace" name="workspace_id">{workspaces.map((w) => <option key={w.id} value={w.id}>{w.name}</option>)}</Select>
      <p className="text-xs text-muted">Email is simulated in this version. The invitation appears in the development outbox.</p>
      <div className="flex justify-end"><Button type="submit" busy={send.isPending}>Send invitation</Button></div>
    </form>
  )
}

type Organization = { name: string; slug: string; agent_refund_limit_minor: number; daily_token_budget: number; retention_days: number }

export function SettingsPage() {
  const cache = useQueryClient()
  const org = useQuery({ queryKey: ['organization'], queryFn: () => api<Organization>('/organization') })
  const workspaces = useWorkspaces()
  const save = useMutation({
    mutationFn: (body: object) => api<Organization>('/organization', { method: 'PATCH', body }),
    onSuccess: (data) => cache.setQueryData(['organization'], data),
  })
  const add = useMutation({
    mutationFn: (name: string) => api('/workspaces', { method: 'POST', body: { name } }),
    onSuccess: () => cache.invalidateQueries({ queryKey: ['workspaces'] }),
  })
  if (org.isPending) return <Loading />
  if (org.error) return <ErrorNotice error={org.error} />
  const o = org.data
  return (
    <>
      <PageHeader title="Settings" description={`${o.name} · sign-in address: ${o.slug}`} />
      <div className="grid items-start gap-4 xl:grid-cols-2">
        <Panel title="Limits and retention">
          <form className="space-y-4" onSubmit={(e) => {
            e.preventDefault()
            const f = new FormData(e.currentTarget)
            save.mutate({
              agent_refund_limit_minor: Math.round(Number(f.get('refund')) * 100),
              daily_token_budget: Number(f.get('budget')), retention_days: Number(f.get('retention')),
            })
          }}>
            <ErrorNotice error={save.error} />
            {save.isSuccess && <Notice tone="good">Settings saved.</Notice>}
            <Input label="Refund limit for agents" name="refund" type="number" min={0} step="0.01" required defaultValue={o.agent_refund_limit_minor / 100}
              hint="Agents can approve refunds up to this amount. Managers can approve any amount." />
            <Input label="Daily AI budget in tokens" name="budget" type="number" min={0} required defaultValue={o.daily_token_budget}
              hint="When it runs out, conversations go to your team." />
            <Input label="Keep conversation text for (days)" name="retention" type="number" min={30} max={3650} required defaultValue={o.retention_days} />
            <Button type="submit" busy={save.isPending}>Save settings</Button>
          </form>
        </Panel>
        <Panel title="Workspaces">
          <ul className="mb-4 divide-y divide-line">{workspaces.data?.items.map((w) => <li key={w.id} className="py-2">{w.name}</li>)}</ul>
          <form className="flex items-end gap-2" onSubmit={(e) => {
            e.preventDefault()
            const form = e.currentTarget
            add.mutate(String(new FormData(form).get('name')), { onSuccess: () => form.reset() })
          }}>
            <div className="flex-1"><Input label="New workspace" name="name" required maxLength={100} placeholder="For example, a second brand" /></div>
            <Button type="submit" variant="secondary" busy={add.isPending}>Add</Button>
          </form>
          <div className="mt-3"><ErrorNotice error={add.error} /></div>
        </Panel>
        <ToolsPanel />
      </div>
    </>
  )
}

type Tool = { name: string; description: string; risk: string; enabled: boolean; always_on: boolean }
const riskLabel: Record<string, string> = { read: 'Reads data', write: 'Changes data', sensitive: 'Needs human approval' }

function ToolsPanel() {
  const cache = useQueryClient()
  const tools = useQuery({ queryKey: ['tools'], queryFn: () => api<{ items: Tool[] }>('/organization/tools') })
  const change = useMutation({
    mutationFn: (t: Tool) => api(`/organization/tools/${t.name}`, { method: 'PATCH', body: { enabled: !t.enabled } }),
    onSettled: () => cache.invalidateQueries({ queryKey: ['tools'] }),
  })
  return (
    <Panel title="What the AI may do">
      <ErrorNotice error={tools.error ?? change.error} />
      {tools.isPending ? <Loading /> : (
        <ul className="divide-y divide-line">{tools.data?.items.map((t) => (
          <li key={t.name} className="py-2.5">
            <label className="flex items-center gap-2.5">
              <input type="checkbox" checked={t.enabled} disabled={t.always_on || change.isPending} onChange={() => change.mutate(t)} />
              <span className="flex-1">{humanize(t.name)}{t.always_on && <span className="text-muted">, always on</span>}</span>
              <Badge tone={t.risk === 'sensitive' ? 'warn' : 'neutral'}>{riskLabel[t.risk]}</Badge>
            </label>
          </li>
        ))}</ul>
      )}
    </Panel>
  )
}

type AuditEntry = { id: number; occurred_at: string; correlation_id: string; actor_type: string; actor_name: string | null; action: string; resource_type: string; resource_id: string | null; outcome: string; detail: Record<string, unknown> }
const outcomeTone: Record<string, Tone> = { success: 'good', denied: 'warn', failure: 'bad' }

export function AuditPage() {
  const [filters, setFilters] = useState<Record<string, string>>({})
  const [open, setOpen] = useState<number | null>(null)
  const { can } = useAuth()
  const log = useInfiniteQuery({
    queryKey: ['audit', filters],
    queryFn: ({ pageParam }) => api<Page<AuditEntry>>(`/audit${query({ ...filters, cursor: pageParam })}`),
    initialPageParam: '',
    getNextPageParam: (last) => last.next_cursor,
    enabled: can('audit.view'),
  })
  const rows = log.data?.pages.flatMap((p) => p.items) ?? []
  return (
    <>
      <PageHeader title="Audit log" description="Every sign-in, change, AI tool call and approval. Records cannot be edited or deleted from the application." />
      <Panel flush>
        <form className="grid gap-3 border-b border-line p-4 sm:grid-cols-2 lg:grid-cols-5 lg:items-end" onSubmit={(e) => {
          e.preventDefault()
          const f = Object.fromEntries(new FormData(e.currentTarget)) as Record<string, string>
          setFilters({ ...f, since: f.since ? new Date(f.since).toISOString() : '' })
        }}>
          <Input label="Action starts with" name="action" placeholder="tool." />
          <Select label="Who" name="actor_type"><option value="">Anyone</option><option value="user">People</option><option value="ai">AI agent</option><option value="system">System</option><option value="platform_admin">Platform</option></Select>
          <Select label="Outcome" name="outcome"><option value="">Any</option><option value="success">Success</option><option value="denied">Denied</option><option value="failure">Failure</option></Select>
          <Input label="Since" name="since" type="datetime-local" />
          <Button type="submit" variant="secondary">Apply filters</Button>
          <div className="sm:col-span-2 lg:col-span-5">
            <Input label="Correlation ID" name="correlation_id" key={filters.correlation_id} defaultValue={filters.correlation_id} hint="Shows everything that happened because of one request" />
          </div>
        </form>
        <ErrorNotice error={log.error} />
        {log.isPending ? <Loading /> : rows.length === 0 ? <Empty title="No matching records" /> : (
          <Table label="Audit records" head={['Time', 'Who', 'Action', 'Target', 'Outcome', '']}>
            {rows.map((r) => (
              <Fragment key={r.id}>
                <tr>
                  <td className="whitespace-nowrap">{formatDateTime(r.occurred_at)}</td>
                  <td>{r.actor_name ?? (r.actor_type === 'ai' ? 'AI agent' : humanize(r.actor_type))}</td>
                  <td className="font-medium">{r.action}</td>
                  <td>{humanize(r.resource_type)}</td>
                  <td><Badge tone={outcomeTone[r.outcome]}>{humanize(r.outcome)}</Badge></td>
                  <td className="text-right"><Button variant="quiet" aria-expanded={open === r.id} onClick={() => setOpen(open === r.id ? null : r.id)}>Details</Button></td>
                </tr>
                {open === r.id && (
                  <tr><td colSpan={6} className="bg-canvas">
                    <dl className="grid gap-x-4 gap-y-1 sm:grid-cols-[8rem_1fr]">
                      <dt className="text-muted">Target ID</dt><dd className="break-all">{r.resource_id ?? '–'}</dd>
                      <dt className="text-muted">Correlation ID</dt>
                      <dd><button type="button" className="break-all text-pine underline" onClick={() => setFilters({ correlation_id: r.correlation_id })}>{r.correlation_id}</button></dd>
                      <dt className="text-muted">Detail</dt><dd><pre className="text-xs whitespace-pre-wrap">{JSON.stringify(r.detail, null, 2)}</pre></dd>
                    </dl>
                  </td></tr>
                )}
              </Fragment>
            ))}
          </Table>
        )}
        {log.hasNextPage && <div className="border-t border-line p-3 text-center"><Button variant="quiet" busy={log.isFetchingNextPage} onClick={() => void log.fetchNextPage()}>Load more</Button></div>}
      </Panel>
    </>
  )
}
