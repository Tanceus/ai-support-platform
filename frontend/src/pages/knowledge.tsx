import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState, type FormEvent } from 'react'
import { useParams, Link, useNavigate } from 'react-router'
import { api, query, rawRequest, type Page } from '../lib/api'
import { useAuth, useMe } from '../lib/auth'
import { formatDateTime, humanize } from '../lib/format'
import { Badge, Button, Dialog, Empty, ErrorNotice, Input, Loading, Notice, PageHeader, Panel, Select, Table, type Tone } from '../lib/ui'

type Metadata = { pages?: number | null; flagged_chunks?: number }
type Doc = {
  id: string; workspace_id: string; title: string; category: string; visibility: 'public' | 'internal'; created_at: string
  version_no: number | null; file_name: string | null; chunk_count: number | null; ready_at: string | null
  latest_version_no: number; latest_status: string; failure_code: string | null; failure_detail: string | null; metadata: Metadata
}
type Version = { version_no: number; file_name: string; size_bytes: number; status: string; failure_detail: string | null; chunk_count: number | null; metadata: Metadata; created_at: string }
type Hit = {
  chunk_id: string; document_id: string; document_title: string; visibility: string; heading: string | null; page: number | null; content: string
  semantic_score: number | null; semantic_rank: number | null; keyword_score: number | null; keyword_rank: number | null
  fused_score: number; rerank_score: number; selected: boolean
}

const categories = ['general', 'shipping', 'returns', 'refunds', 'subscription', 'product']
const accept = '.pdf,.docx,.txt,.md,.html,.htm,.csv'
const statusTone = (s: string): Tone => (s === 'ready' ? 'good' : s === 'failed' ? 'bad' : 'warn')
const working = (s: string) => s !== 'ready' && s !== 'failed'
const size = (bytes: number) => (bytes < 1024 * 1024 ? `${Math.max(1, Math.round(bytes / 1024))} KB` : `${(bytes / 1024 / 1024).toFixed(1)} MB`)

const VisibilityBadge = ({ value }: { value: string }) =>
  <Badge tone={value === 'public' ? 'neutral' : 'warn'}>{value === 'public' ? 'Customers' : 'Staff only'}</Badge>

export function KnowledgePage() {
  const { can } = useAuth()
  const [filters, setFilters] = useState({ status: '', visibility: '', category: '' })
  const [uploading, setUploading] = useState(false)
  const cache = useQueryClient()
  const docs = useInfiniteQuery({
    queryKey: ['documents', filters],
    queryFn: ({ pageParam }) => api<Page<Doc>>(`/documents${query({ ...filters, cursor: pageParam })}`),
    initialPageParam: '',
    getNextPageParam: (last) => last.next_cursor,
    // Poll only while something is being processed.
    refetchInterval: (q) => (q.state.data?.pages.some((p) => p.items.some((d) => working(d.latest_status))) ? 2000 : false),
  })
  const rows = docs.data?.pages.flatMap((p) => p.items) ?? []
  const filter = (name: keyof typeof filters, label: string, options: string[]) => (
    <Select label={label} hideLabel value={filters[name]} onChange={(e) => setFilters({ ...filters, [name]: e.target.value })}>
      <option value="">{label}: all</option>
      {options.map((o) => <option key={o} value={o}>{humanize(o)}</option>)}
    </Select>
  )
  return (
    <>
      <PageHeader title="Knowledge base" description="The AI answers policy questions only from these documents."
        actions={<>
          <Link to="/knowledge/search" className="rounded-md border border-line bg-panel px-3.5 py-2 font-medium hover:bg-slate-soft">Test a question</Link>
          {can('knowledge.manage') && <Button onClick={() => setUploading(true)}>Upload document</Button>}
        </>} />
      <Panel flush title="Documents" actions={<div className="flex flex-wrap gap-2">
        {filter('category', 'Category', categories)}{filter('visibility', 'Audience', ['public', 'internal'])}{filter('status', 'Status', ['ready', 'failed'])}
      </div>}>
        <ErrorNotice error={docs.error} />
        {docs.isPending ? <Loading /> : rows.length === 0 ? (
          <Empty title="No documents">{can('knowledge.manage') ? 'Upload your shipping, returns and refund policies to get started.' : 'Ask an administrator to upload your policies.'}</Empty>
        ) : (
          <Table label="Documents" head={['Title', 'Category', 'Audience', 'Status', 'Passages', 'Updated']}>
            {rows.map((d) => (
              <tr key={d.id}>
                <td className="min-w-48"><Link to={`/knowledge/${d.id}`} className="font-medium text-pine underline-offset-2 hover:underline">{d.title}</Link>
                  {!!d.metadata.flagged_chunks && <p className="text-xs text-brick">Contains text that looks like instructions to the AI. Please review.</p>}</td>
                <td>{humanize(d.category)}</td>
                <td><VisibilityBadge value={d.visibility} /></td>
                <td><Badge tone={statusTone(d.latest_status)}>{humanize(d.latest_status)}</Badge>
                  {d.failure_detail && <p className="mt-1 max-w-60 text-xs text-brick">{d.failure_detail}{d.version_no && ` Version ${d.version_no} is still in use.`}</p>}</td>
                <td>{d.chunk_count ?? '–'}</td>
                <td className="whitespace-nowrap">{formatDateTime(d.ready_at ?? d.created_at)}</td>
              </tr>
            ))}
          </Table>
        )}
        {docs.hasNextPage && <div className="border-t border-line p-3 text-center"><Button variant="quiet" busy={docs.isFetchingNextPage} onClick={() => void docs.fetchNextPage()}>Load more</Button></div>}
      </Panel>
      <Dialog open={uploading} title="Upload document" onClose={() => setUploading(false)}>
        <UploadForm onDone={() => { setUploading(false); void cache.invalidateQueries({ queryKey: ['documents'] }) }} />
      </Dialog>
    </>
  )
}

function UploadForm({ onDone }: { onDone: () => void }) {
  const { workspaces } = useMe()
  const [title, setTitle] = useState('')
  const [key] = useState(() => crypto.randomUUID())
  const upload = useMutation({ mutationFn: (body: FormData) => api('/documents', { method: 'POST', body, key }), onSuccess: onDone })
  const submit = (e: FormEvent<HTMLFormElement>) => { e.preventDefault(); upload.mutate(new FormData(e.currentTarget)) }
  return (
    <form onSubmit={submit} className="space-y-4">
      <ErrorNotice error={upload.error} />
      <Input label="File" name="file" type="file" accept={accept} required hint="PDF, DOCX, TXT, MD, HTML or CSV, up to 20 MB. Scanned PDFs are not supported."
        onChange={(e) => { const name = e.target.files?.[0]?.name; if (name && !title) setTitle(name.replace(/\.\w+$/, '').replace(/[-_]+/g, ' ')) }} />
      <Input label="Title" name="title" required maxLength={200} value={title} onChange={(e) => setTitle(e.target.value)} hint="Customers see this title next to answers" />
      <Select label="Category" name="category">{categories.map((c) => <option key={c} value={c}>{humanize(c)}</option>)}</Select>
      <Select label="Audience" name="visibility" defaultValue="internal" hint="Staff-only documents are never used in answers to customers">
        <option value="internal">Staff only</option><option value="public">Can be used in customer answers</option>
      </Select>
      <Select label="Workspace" name="workspace_id">{workspaces.map((w) => <option key={w.id} value={w.id}>{w.name}</option>)}</Select>
      <div className="flex justify-end"><Button type="submit" busy={upload.isPending}>Upload</Button></div>
    </form>
  )
}

export function DocumentPage() {
  const { id } = useParams()
  const { can } = useAuth()
  const navigate = useNavigate()
  const cache = useQueryClient()
  const [confirming, setConfirming] = useState(false)
  const doc = useQuery({
    queryKey: ['document', id],
    queryFn: () => api<Doc & { versions: Version[] }>(`/documents/${id}`),
    refetchInterval: (q) => (q.state.data && working(q.state.data.latest_status) ? 1500 : false),
  })
  const refresh = () => cache.invalidateQueries({ predicate: (q) => ['document', 'documents'].includes(String(q.queryKey[0])) })
  const act = useMutation({ mutationFn: ({ path = '', ...o }: { path?: string; method: string; body?: unknown }) => api(`/documents/${id}${path}`, o), onSuccess: refresh })
  const remove = useMutation({ mutationFn: () => api(`/documents/${id}`, { method: 'DELETE' }), onSuccess: () => { void refresh(); void navigate('/knowledge') } })
  if (doc.isPending) return <Loading />
  if (doc.error) return <ErrorNotice error={doc.error} />
  const d = doc.data
  const manage = can('knowledge.manage')
  const download = async (v: Version) => {
    const url = URL.createObjectURL(await (await rawRequest(`/documents/${id}/versions/${v.version_no}/content`)).blob())
    Object.assign(document.createElement('a'), { href: url, download: v.file_name }).click()
    URL.revokeObjectURL(url)
  }
  return (
    <>
      <PageHeader title={d.title} actions={manage && <>
        <Button variant="secondary" busy={act.isPending} onClick={() => act.mutate({ path: '/reindex', method: 'POST' })}>Process again</Button>
        <Button variant="danger" onClick={() => setConfirming(true)}>Delete</Button>
      </>} />
      <div className="space-y-4">
        <ErrorNotice error={act.error} />
        {!!d.metadata.flagged_chunks && <Notice tone="warn">Some passages look like instructions to the AI. The AI treats document text as information only, but please check that this content belongs here.</Notice>}
        {d.failure_detail && <Notice tone="bad">Version {d.latest_version_no} failed: {d.failure_detail}{d.version_no && ` Version ${d.version_no} is still in use.`}</Notice>}
        <div className="grid items-start gap-4 xl:grid-cols-[20rem_1fr]">
          <Panel title="Details">
            <form key={`${d.title}${d.category}${d.visibility}`} className="space-y-4" onSubmit={(e) => { e.preventDefault(); act.mutate({ method: 'PATCH', body: Object.fromEntries(new FormData(e.currentTarget)) }) }}>
              <Input label="Title" name="title" defaultValue={d.title} required maxLength={200} disabled={!manage} />
              <Select label="Category" name="category" defaultValue={d.category} disabled={!manage}>{categories.map((c) => <option key={c} value={c}>{humanize(c)}</option>)}</Select>
              <Select label="Audience" name="visibility" defaultValue={d.visibility} disabled={!manage}>
                <option value="internal">Staff only</option><option value="public">Can be used in customer answers</option>
              </Select>
              {manage && <Button type="submit" variant="secondary" busy={act.isPending}>Save details</Button>}
            </form>
          </Panel>
          <Panel flush title="Versions">
            <Table label="Versions" head={['Version', 'File', 'Size', 'Status', 'Passages', 'Uploaded', '']}>
              {d.versions.map((v) => (
                <tr key={v.version_no}>
                  <td>{v.version_no} {v.version_no === d.version_no && <Badge tone="good">In use</Badge>}</td>
                  <td className="break-all">{v.file_name}</td><td className="whitespace-nowrap">{size(v.size_bytes)}</td>
                  <td><Badge tone={statusTone(v.status)}>{humanize(v.status)}</Badge></td>
                  <td>{v.chunk_count ?? '–'}</td><td className="whitespace-nowrap">{formatDateTime(v.created_at)}</td>
                  <td><Button variant="quiet" onClick={() => void download(v)}>Download</Button></td>
                </tr>
              ))}
            </Table>
            {manage && (
              <form className="flex flex-wrap items-end gap-2 border-t border-line p-4" onSubmit={(e) => {
                e.preventDefault()
                const form = e.currentTarget
                act.mutate({ path: '/versions', method: 'POST', body: new FormData(form) }, { onSuccess: () => form.reset() })
              }}>
                <div className="min-w-60 flex-1"><Input label="Upload a new version" name="file" type="file" accept={accept} required hint="The current version stays in use until the new one is ready" /></div>
                <Button type="submit" variant="secondary" busy={act.isPending}>Upload</Button>
              </form>
            )}
          </Panel>
        </div>
      </div>
      <Dialog open={confirming} title={`Delete “${d.title}”?`} onClose={() => setConfirming(false)}>
        <p>The AI stops using it immediately. All {d.versions.length} stored versions are deleted and cannot be recovered. Earlier answers keep the excerpts they quoted.</p>
        <ErrorNotice error={remove.error} />
        <div className="flex justify-end gap-2">
          <Button variant="secondary" onClick={() => setConfirming(false)}>Keep it</Button>
          <Button variant="danger" busy={remove.isPending} onClick={() => remove.mutate()}>Delete document</Button>
        </div>
      </Dialog>
    </>
  )
}

const score = (value: number | null, rank?: number | null) => (value === null ? '–' : `${value.toFixed(3)}${rank ? ` (#${rank})` : ''}`)

export function SearchTestPage() {
  const { workspaces } = useMe()
  const search = useMutation({ mutationFn: (body: object) => api<{ items: Hit[]; threshold: number }>('/knowledge/search', { method: 'POST', body }) })
  const used = search.data?.items.filter((h) => h.selected).length ?? 0
  return (
    <>
      <PageHeader title="Test a question" description="See which passages the AI would receive, and why." actions={<Link to="/knowledge" className="font-medium text-pine underline underline-offset-2">Back to documents</Link>} />
      <div className="space-y-4">
        <Panel>
          <form className="grid gap-3 md:grid-cols-[1fr_14rem_12rem_auto] md:items-end" onSubmit={(e) => {
            e.preventDefault()
            const f = new FormData(e.currentTarget)
            search.mutate({ query: f.get('query'), workspace_id: f.get('workspace_id'), as_customer: f.get('audience') === 'customer' })
          }}>
            <Input label="Question" name="query" required minLength={2} maxLength={500} placeholder="How long do I have to return boots?" />
            <Select label="Search as" name="audience"><option value="customer">Customer</option><option value="staff">Staff, with internal documents</option></Select>
            <Select label="Workspace" name="workspace_id">{workspaces.map((w) => <option key={w.id} value={w.id}>{w.name}</option>)}</Select>
            <Button type="submit" busy={search.isPending}>Search</Button>
          </form>
        </Panel>
        <ErrorNotice error={search.error} />
        {search.data && (used === 0
          ? <Notice tone="warn">No passage is relevant enough. The AI would say that it has no confirmed answer.</Notice>
          : <Notice tone="good">{used} {used === 1 ? 'passage' : 'passages'} would be used. The relevance threshold is {search.data.threshold}.</Notice>)}
        {search.data?.items.map((h) => (
          <article key={h.chunk_id} className={`rounded-lg border bg-panel p-4 ${h.selected ? 'border-pine/50' : 'border-line opacity-75'}`}>
            <div className="flex flex-wrap items-center gap-2">
              <Link to={`/knowledge/${h.document_id}`} className="font-medium text-pine hover:underline">{h.document_title}</Link>
              <span className="text-muted">{[h.heading, h.page && `page ${h.page}`].filter(Boolean).join(', ')}</span>
              <Badge tone={h.selected ? 'good' : 'neutral'}>{h.selected ? 'Used' : 'Not used'}</Badge>
              {h.visibility === 'internal' && <VisibilityBadge value="internal" />}
            </div>
            <p className="mt-2 max-w-3xl whitespace-pre-line">{h.content}</p>
            <dl className="mt-3 flex flex-wrap gap-x-6 gap-y-1 text-xs tabular-nums">
              {[['Relevance', score(h.rerank_score)], ['Meaning', score(h.semantic_score, h.semantic_rank)], ['Keywords', score(h.keyword_score, h.keyword_rank)], ['Combined', score(h.fused_score)]].map(([k, v]) => (
                <div key={k} className="flex gap-1.5"><dt className="text-muted">{k}</dt><dd>{v}</dd></div>
              ))}
            </dl>
          </article>
        ))}
      </div>
    </>
  )
}
