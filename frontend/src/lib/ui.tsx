import {
  useEffect, useId, useRef,
  type ButtonHTMLAttributes, type InputHTMLAttributes, type ReactNode, type SelectHTMLAttributes,
  type TextareaHTMLAttributes,
} from 'react'
import { ApiError } from './api'

const join = (...parts: (string | false | undefined)[]) => parts.filter(Boolean).join(' ')

type Variant = 'primary' | 'secondary' | 'danger' | 'quiet'
const variants: Record<Variant, string> = {
  primary: 'bg-pine text-white hover:bg-pine-dark',
  secondary: 'bg-panel text-ink border border-line hover:bg-slate-soft',
  danger: 'bg-panel text-brick border border-brick/40 hover:bg-brick-soft',
  quiet: 'text-pine hover:bg-pine-soft',
}

export function Button({
  variant = 'primary', busy, className, children, ...rest
}: ButtonHTMLAttributes<HTMLButtonElement> & { variant?: Variant; busy?: boolean }) {
  return (
    <button
      type="button"
      {...rest}
      disabled={rest.disabled || busy}
      aria-busy={busy}
      className={join(
        'inline-flex min-h-9 items-center justify-center gap-2 rounded-md px-3.5 py-1.5 font-medium disabled:opacity-55',
        variants[variant], className,
      )}
    >
      {children}
    </button>
  )
}

const control = 'w-full rounded-md border border-line bg-panel px-3 py-2 placeholder:text-muted/70 aria-[invalid=true]:border-brick'

type FieldProps = { label: string; hint?: ReactNode; error?: string; hideLabel?: boolean }

function Field({ label, hint, error, hideLabel, id, children }: FieldProps & { id: string; children: ReactNode }) {
  return (
    <div className="space-y-1">
      <label htmlFor={id} className={hideLabel ? 'sr-only' : 'block font-medium'}>{label}</label>
      {children}
      {hint && !error && <p id={`${id}-note`} className="text-xs text-muted">{hint}</p>}
      {error && <p id={`${id}-note`} className="text-xs text-brick">{error}</p>}
    </div>
  )
}

export function Input({ label, hint, error, hideLabel, ...rest }: FieldProps & InputHTMLAttributes<HTMLInputElement>) {
  const id = useId()
  return (
    <Field {...{ label, hint, error, hideLabel, id }}>
      <input id={id} aria-invalid={!!error} aria-describedby={hint || error ? `${id}-note` : undefined} className={control} {...rest} />
    </Field>
  )
}

export function Textarea({ label, hint, error, hideLabel, ...rest }: FieldProps & TextareaHTMLAttributes<HTMLTextAreaElement>) {
  const id = useId()
  return (
    <Field {...{ label, hint, error, hideLabel, id }}>
      <textarea id={id} rows={3} aria-invalid={!!error} aria-describedby={hint || error ? `${id}-note` : undefined} className={control} {...rest} />
    </Field>
  )
}

export function Select({ label, hint, error, hideLabel, children, ...rest }: FieldProps & SelectHTMLAttributes<HTMLSelectElement>) {
  const id = useId()
  return (
    <Field {...{ label, hint, error, hideLabel, id }}>
      <select id={id} className={control} {...rest}>{children}</select>
    </Field>
  )
}

export type Tone = 'neutral' | 'good' | 'warn' | 'bad'
const tones: Record<Tone, string> = {
  neutral: 'bg-slate-soft text-ink',
  good: 'bg-pine-soft text-pine',
  warn: 'bg-amber-soft text-amber-ink',
  bad: 'bg-brick-soft text-brick',
}

export const Badge = ({ tone = 'neutral', children }: { tone?: Tone; children: ReactNode }) => (
  <span className={join('inline-flex items-center rounded px-1.5 py-0.5 text-xs font-medium whitespace-nowrap', tones[tone])}>
    {children}
  </span>
)

export function Notice({ tone = 'neutral', children }: { tone?: Tone; children: ReactNode }) {
  return <div role={tone === 'bad' ? 'alert' : 'status'} className={join('rounded-md px-3 py-2', tones[tone])}>{children}</div>
}

export function ErrorNotice({ error }: { error: unknown }) {
  if (!error) return null
  const known = error instanceof ApiError
  return (
    <Notice tone="bad">
      <p className="font-medium">{known ? error.message : 'Something went wrong. Please try again.'}</p>
      {known && error.detail && <p>{error.detail}</p>}
      {known && error.fields.length > 0 && (
        <ul className="mt-1 list-disc pl-5">
          {error.fields.map((f) => <li key={f.field + f.message}>{f.field.replaceAll('_', ' ')}: {f.message}</li>)}
        </ul>
      )}
    </Notice>
  )
}

export function useTitle(title: string) {
  useEffect(() => { document.title = `${title} · Support Desk` }, [title])
}

export function PageHeader({ title, description, actions }: { title: string; description?: string; actions?: ReactNode }) {
  useTitle(title)
  return (
    <header className="mb-5 flex flex-wrap items-end justify-between gap-3">
      <div>
        <h1 className="text-xl font-semibold tracking-tight">{title}</h1>
        {description && <p className="mt-0.5 max-w-2xl text-muted">{description}</p>}
      </div>
      {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
    </header>
  )
}

export function Panel({ title, actions, children, flush }: { title?: string; actions?: ReactNode; children: ReactNode; flush?: boolean }) {
  return (
    <section className="rounded-lg border border-line bg-panel">
      {(title || actions) && (
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line px-4 py-2.5">
          {title && <h2 className="font-semibold">{title}</h2>}
          {actions}
        </div>
      )}
      <div className={flush ? '' : 'p-4'}>{children}</div>
    </section>
  )
}

export function Table({ label, head, children }: { label: string; head: string[]; children: ReactNode }) {
  return (
    <div className="overflow-x-auto" tabIndex={0} role="region" aria-label={label}>
      <table className="w-full border-collapse text-left [&_td]:px-4 [&_td]:py-2.5 [&_td]:align-top [&_tbody_tr]:border-t [&_tbody_tr]:border-line">
        <thead className="text-xs text-muted">
          <tr>{head.map((h) => <th key={h} scope="col" className="px-4 py-2 font-medium whitespace-nowrap">{h}</th>)}</tr>
        </thead>
        <tbody>{children}</tbody>
      </table>
    </div>
  )
}

export const Empty = ({ title, children }: { title: string; children?: ReactNode }) => (
  <div className="px-4 py-10 text-center">
    <p className="font-medium">{title}</p>
    {children && <div className="mx-auto mt-1 max-w-md text-muted">{children}</div>}
  </div>
)

export const Loading = ({ label = 'Loading' }: { label?: string }) => (
  <p role="status" className="px-4 py-8 text-center text-muted">{label}…</p>
)

export function Dialog({ open, title, onClose, children }: { open: boolean; title: string; onClose: () => void; children: ReactNode }) {
  const ref = useRef<HTMLDialogElement>(null)
  const id = useId()
  useEffect(() => {
    const dialog = ref.current
    if (open && dialog && !dialog.open) dialog.showModal()
    if (!open && dialog?.open) dialog.close()
  }, [open])
  return (
    <dialog ref={ref} aria-labelledby={id} onClose={onClose}
      className="m-auto w-[min(32rem,calc(100vw-2rem))] rounded-lg border border-line bg-panel p-0 text-ink backdrop:bg-ink/40">
      <div className="space-y-4 p-5">
        <h2 id={id} className="text-base font-semibold">{title}</h2>
        {open && children}
      </div>
    </dialog>
  )
}
