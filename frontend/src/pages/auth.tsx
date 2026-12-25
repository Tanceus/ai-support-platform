import { useMutation } from '@tanstack/react-query'
import { useState, type FormEvent } from 'react'
import { Link, useSearchParams } from 'react-router'
import { api } from '../lib/api'
import { useAuth } from '../lib/auth'
import { AuthLayout } from '../lib/layout'
import { Button, ErrorNotice, Input, Notice, useTitle } from '../lib/ui'

type Token = { access_token: string }
type Values = Record<string, string>

function useForm(path: string, onDone: (result: Token | undefined, values: Values) => void | Promise<void>, extra: Values = {}) {
  const mutation = useMutation({
    mutationFn: async (values: Values) =>
      onDone(await api<Token | undefined>(path, { method: 'POST', body: { ...values, ...extra } }), values),
  })
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    mutation.mutate(Object.fromEntries(new FormData(event.currentTarget)) as Values)
  }
  return { submit, busy: mutation.isPending, error: mutation.error, done: mutation.isSuccess }
}

const NewPassword = () => (
  <Input label="Password" name="password" type="password" autoComplete="new-password" minLength={12} required hint="At least 12 characters" />
)
const link = 'font-medium text-pine underline underline-offset-2'


export function LoginPage() {
  useTitle('Sign in')
  const { start } = useAuth()
  const [params] = useSearchParams()
  const form = useForm('/auth/login', (result) => start(result!.access_token))
  return (
    <AuthLayout title="Sign in" intro="For support teams and customers.">
      <form onSubmit={form.submit} className="space-y-4">
        {params.get('ready') && <Notice tone="good">Your account is ready. Sign in to continue.</Notice>}
        <ErrorNotice error={form.error} />
        <Input label="Organization address" name="tenant_slug" defaultValue={params.get('org') ?? ''} autoCapitalize="none" autoComplete="organization" required placeholder="northwind" />
        <Input label="Email" name="email" type="email" autoComplete="username" required />
        <Input label="Password" name="password" type="password" autoComplete="current-password" required />
        <Button type="submit" busy={form.busy} className="w-full">Sign in</Button>
      </form>
      <p className="mt-5 text-muted">Need help from a company? <Link className={link} to="/signup">Create a customer account</Link></p>
      <p className="mt-1 text-muted">Setting up a support team? <Link className={link} to="/register">Register an organization</Link></p>
    </AuthLayout>
  )
}

export function RegisterPage() {
  useTitle('Register an organization')
  const { start } = useAuth()
  const [slug, setSlug] = useState('')
  const form = useForm('/auth/register', (result) => start(result!.access_token))
  return (
    <AuthLayout title="Register an organization" intro="You become its first administrator.">
      <form onSubmit={form.submit} className="space-y-4">
        <ErrorNotice error={form.error} />
        <Input label="Organization name" name="organization_name" required maxLength={100}
          onChange={(e) => setSlug(e.target.value.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '').slice(0, 50))} />
        <Input label="Organization address" name="tenant_slug" value={slug} onChange={(e) => setSlug(e.target.value)} required
          pattern="[a-z0-9][a-z0-9\-]{1,48}[a-z0-9]" hint="Your team types this to sign in. Lowercase letters, numbers and hyphens." />
        <Input label="Your name" name="display_name" autoComplete="name" required maxLength={100} />
        <Input label="Work email" name="email" type="email" autoComplete="username" required />
        <NewPassword />
        <Button type="submit" busy={form.busy} className="w-full">Register</Button>
      </form>
      <p className="mt-5 text-muted"><Link className={link} to="/login">Back to sign in</Link></p>
    </AuthLayout>
  )
}

export function SignupPage() {
  useTitle('Create a customer account')
  const [params] = useSearchParams()
  const form = useForm('/auth/customer-signup', () => {})
  return (
    <AuthLayout title="Create a customer account">
      {form.done ? (
        <Notice tone="good">Check your email for a link to confirm your address.</Notice>
      ) : (
        <form onSubmit={form.submit} className="space-y-4">
          <ErrorNotice error={form.error} />
          <Input label="Company address" name="tenant_slug" defaultValue={params.get('org') ?? ''} required hint="The short name the company gave you, such as northwind" />
          <Input label="Your name" name="display_name" autoComplete="name" required maxLength={100} />
          <Input label="Email" name="email" type="email" autoComplete="username" required hint="Use the address from your orders" />
          <NewPassword />
          <Button type="submit" busy={form.busy} className="w-full">Create account</Button>
        </form>
      )}
      <p className="mt-5 text-muted"><Link className={link} to="/login">Back to sign in</Link></p>
    </AuthLayout>
  )
}

/** Tokens arrive after "#", so they are never sent to a server or stored in its logs. */
const tokenFromHash = () => window.location.hash.slice(1)

export function VerifyPage() {
  useTitle('Confirm your email')
  const [token] = useState(tokenFromHash)
  const form = useForm('/auth/verify-email', () => { window.location.assign('/login?ready=1') }, { token })
  return (
    <AuthLayout title="Confirm your email" intro="Enter the password you chose when you signed up.">
      <form onSubmit={form.submit} className="space-y-4">
        <ErrorNotice error={form.error} />
        <Input label="Password" name="password" type="password" autoComplete="current-password" required />
        <Button type="submit" busy={form.busy} className="w-full">Confirm</Button>
      </form>
    </AuthLayout>
  )
}

export function InvitePage() {
  useTitle('Join your team')
  const [token] = useState(tokenFromHash)
  const form = useForm('/auth/accept-invite', () => { window.location.assign('/login?ready=1') }, { token })
  return (
    <AuthLayout title="Join your team">
      <form onSubmit={form.submit} className="space-y-4">
        <ErrorNotice error={form.error} />
        <Input label="Your name" name="display_name" autoComplete="name" required maxLength={100} />
        <NewPassword />
        <Button type="submit" busy={form.busy} className="w-full">Join</Button>
      </form>
    </AuthLayout>
  )
}
