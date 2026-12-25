import { Navigate, Route, Routes } from 'react-router'
import { useAuth } from './lib/auth'
import { StaffLayout } from './lib/layout'
import { Loading } from './lib/ui'
import { AuditPage, SettingsPage, UsersPage } from './pages/admin'
import { AnalyticsPage, DashboardPage } from './pages/analytics'
import { CustomerLayout, MyTicketsPage, SupportPage } from './pages/customer'
import { InboxPage, WorkspacePage } from './pages/desk'
import { DocumentPage, KnowledgePage, SearchTestPage } from './pages/knowledge'
import { ApprovalsPage, TicketPage, TicketsPage } from './pages/work'
import { InvitePage, LoginPage, RegisterPage, SignupPage, VerifyPage } from './pages/auth'

export function App() {
  const { me, loading } = useAuth()
  if (loading) return <Loading />
  return (
    <Routes>
      <Route path="/invite" element={<InvitePage />} />
      <Route path="/verify" element={<VerifyPage />} />
      {me?.role === 'customer' ? (
        <Route element={<CustomerLayout />}>
          <Route path="/support" element={<SupportPage />} />
          <Route path="/support/:id" element={<SupportPage />} />
          <Route path="/my-tickets" element={<MyTicketsPage />} />
          <Route path="*" element={<Navigate to="/support" replace />} />
        </Route>
      ) : me ? (
        <Route element={<StaffLayout />}>
          <Route path="/" element={<DashboardPage />} />
          <Route path="/analytics" element={<AnalyticsPage />} />
          <Route path="/inbox" element={<InboxPage />} />
          <Route path="/inbox/:id" element={<WorkspacePage />} />
          <Route path="/approvals" element={<ApprovalsPage />} />
          <Route path="/tickets" element={<TicketsPage />} />
          <Route path="/tickets/:id" element={<TicketPage />} />
          <Route path="/knowledge" element={<KnowledgePage />} />
          <Route path="/knowledge/search" element={<SearchTestPage />} />
          <Route path="/knowledge/:id" element={<DocumentPage />} />
          <Route path="/users" element={<UsersPage />} />
          <Route path="/audit" element={<AuditPage />} />
          <Route path="/settings" element={<SettingsPage />} />
          <Route path="*" element={<Navigate to="/" replace />} />
        </Route>
      ) : (
        <>
          <Route path="/register" element={<RegisterPage />} />
          <Route path="/signup" element={<SignupPage />} />
          <Route path="/login" element={<LoginPage />} />
          <Route path="*" element={<Navigate to="/login" replace />} />
        </>
      )}
    </Routes>
  )
}
