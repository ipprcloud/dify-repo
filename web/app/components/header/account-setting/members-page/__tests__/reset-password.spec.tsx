import type { Member } from '@/models/common'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import copy from 'copy-to-clipboard'
import { ToastHost } from '@/app/components/base/ui/toast'
import { request } from '@/service/base'
import ResetPassword from '../reset-password'

vi.mock('@/service/base', () => ({ request: vi.fn() }))
vi.mock('copy-to-clipboard', () => ({ default: vi.fn(() => true) }))

const member: Member = {
  id: '11111111-1111-4111-8111-111111111111',
  email: 'member@example.com',
  name: 'Member',
  avatar: '',
  avatar_url: '',
  status: 'active',
  role: 'editor',
  created_at: '0',
  last_login_at: '0',
  last_active_at: '0',
}

const renderResetPassword = () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={client}>
      <ResetPassword member={member} />
      <ToastHost />
    </QueryClientProvider>,
  )
  return client
}

const openDialog = () => {
  fireEvent.click(screen.getByRole('button', { name: 'common.members.resetPassword' }))
  return screen.getByRole('alertdialog')
}

// Exercise the actual contract, mutation, and dialog; only the HTTP transport is mocked.
describe('Member password reset', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(copy).mockReturnValue(true)
    vi.mocked(request).mockResolvedValue(new Response(JSON.stringify({ password: 'YWJjMTIzNDU2Nzg5' }), {
      headers: { 'Content-Type': 'application/json' },
    }))
  })

  it('should require confirmation and allow cancellation without a request', () => {
    renderResetPassword()

    const dialog = openDialog()
    expect(within(dialog).getByText(/common.members.resetPasswordConfirm/)).toHaveTextContent(member.email)
    expect(request).not.toHaveBeenCalled()
    fireEvent.click(within(dialog).getByRole('button', { name: 'common.operation.cancel' }))

    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
    expect(request).not.toHaveBeenCalled()
  })

  it('should show and copy the returned password unchanged, then forget it on close', async () => {
    const client = renderResetPassword()
    const dialog = openDialog()

    fireEvent.click(within(dialog).getByRole('button', { name: 'common.members.resetPassword' }))

    expect(await screen.findByRole('textbox', { name: 'common.members.newPassword' })).toHaveValue('YWJjMTIzNDU2Nzg5')
    expect(request).toHaveBeenCalledWith(
      expect.stringContaining(`/workspaces/current/members/${member.id}/reset-password`),
      expect.any(Object),
      expect.objectContaining({ request: expect.objectContaining({ method: 'POST' }) }),
    )
    fireEvent.click(screen.getByRole('button', { name: 'common.operation.copy' }))
    expect(copy).toHaveBeenCalledWith('YWJjMTIzNDU2Nzg5')
    fireEvent.click(screen.getByRole('button', { name: 'common.operation.close' }))

    await waitFor(() => expect(client.getMutationCache().getAll()).toHaveLength(0))
    openDialog()
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument()
    expect(request).toHaveBeenCalledTimes(1)
  })

  it('should block duplicate submission and dismissal while the request is pending', async () => {
    let finish: (response: Response) => void = () => {}
    vi.mocked(request).mockReturnValue(new Promise<Response>((resolve) => {
      finish = resolve
    }))
    renderResetPassword()
    const dialog = openDialog()
    const confirm = within(dialog).getByRole('button', { name: 'common.members.resetPassword' })

    fireEvent.click(confirm)
    await waitFor(() => expect(confirm).toBeDisabled())
    fireEvent.click(confirm)
    expect(within(dialog).getByRole('button', { name: 'common.operation.cancel' })).toBeDisabled()
    expect(request).toHaveBeenCalledTimes(1)

    await act(async () => {
      finish(new Response(JSON.stringify({ password: 'new-password' }), { headers: { 'Content-Type': 'application/json' } }))
    })
    expect(await screen.findByRole('textbox')).toHaveValue('new-password')
  })

  it('should keep a failed request retryable without automatically resetting again', async () => {
    vi.mocked(request).mockRejectedValueOnce(new Error('Forbidden'))
    renderResetPassword()
    const dialog = openDialog()

    fireEvent.click(within(dialog).getByRole('button', { name: 'common.members.resetPassword' }))

    expect(await screen.findByRole('alert')).toHaveTextContent('common.members.resetPasswordError')
    expect(request).toHaveBeenCalledTimes(1)
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument()
    expect(within(dialog).getByRole('button', { name: 'common.members.resetPassword' })).toBeEnabled()
  })

  it('should keep the password available for manual copying when clipboard access fails', async () => {
    vi.mocked(copy).mockReturnValue(false)
    renderResetPassword()
    const dialog = openDialog()
    fireEvent.click(within(dialog).getByRole('button', { name: 'common.members.resetPassword' }))
    await screen.findByRole('textbox')

    fireEvent.click(screen.getByRole('button', { name: 'common.operation.copy' }))

    expect(await screen.findByText('common.members.resetPasswordCopyError')).toBeInTheDocument()
    expect(screen.getByRole('textbox')).toHaveValue('YWJjMTIzNDU2Nzg5')
  })
})
