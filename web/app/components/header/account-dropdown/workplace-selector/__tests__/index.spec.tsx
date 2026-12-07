import type { IWorkspace } from '@/models/common'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { toast } from '@/app/components/base/ui/toast'
import { useWorkspacesContext } from '@/context/workspace-context'
import { useSwitchWorkspace } from '@/service/use-switch-workspace'
import WorkplaceSelector from '../index'

vi.mock('@/context/workspace-context', () => ({ useWorkspacesContext: vi.fn() }))
vi.mock('@/context/app-context', () => ({ useAppContext: () => ({ currentWorkspace: { role: 'owner' } }) }))
vi.mock('@/service/use-switch-workspace', () => ({ useSwitchWorkspace: vi.fn() }))

const workspaces: IWorkspace[] = [
  { id: 'one', name: 'Tenant One', current: true, plan: 'sandbox', status: 'normal', created_at: 0 },
  { id: 'two', name: 'Tenant Two', current: false, plan: 'sandbox', status: 'normal', created_at: 0 },
]

describe('Workspace switching', () => {
  const mutate = vi.fn()
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(useWorkspacesContext).mockReturnValue({ workspaces })
    vi.mocked(useSwitchWorkspace).mockReturnValue({ mutate } as unknown as ReturnType<typeof useSwitchWorkspace>)
  })

  const open = async () => {
    render(<WorkplaceSelector />)
    fireEvent.click(screen.getByRole('button', { name: /workspaceSwitcher.label/ }))
    return screen.findByRole('menu')
  }

  it('marks the current tenant and prevents switching to it', async () => {
    await open()
    const current = screen.getByRole('menuitem', { name: /Tenant One/ })
    expect(current).toHaveAttribute('aria-disabled', 'true')
    fireEvent.click(current)
    expect(mutate).not.toHaveBeenCalled()
  })

  it('sends the selected tenant and blocks repeated switching', async () => {
    await open()
    fireEvent.click(screen.getByRole('menuitem', { name: /Tenant Two/ }))
    expect(mutate).toHaveBeenCalledWith({ body: { tenant_id: 'two' } }, expect.any(Object))
    expect(screen.getByRole('button', { name: /workspaceSwitcher.label/ })).toBeDisabled()
  })

  it('allows retry after a failed switch', async () => {
    const error = vi.spyOn(toast, 'error')
    mutate.mockImplementation((_input, callbacks) => callbacks.onError())
    await open()
    fireEvent.click(screen.getByRole('menuitem', { name: /Tenant Two/ }))
    await waitFor(() => expect(screen.getByRole('button', { name: /workspaceSwitcher.label/ })).not.toBeDisabled())
    expect(error).toHaveBeenCalled()
    error.mockRestore()
  })

  it('explains why only one tenant is available', async () => {
    vi.mocked(useWorkspacesContext).mockReturnValue({ workspaces: [workspaces[0]] })
    await open()
    expect(screen.getByText('common.workspaceSwitcher.single')).toBeInTheDocument()
  })

  it('disables the selector until workspaces are available', () => {
    vi.mocked(useWorkspacesContext).mockReturnValue({ workspaces: [] })
    render(<WorkplaceSelector />)
    expect(screen.getByRole('button', { name: /workspaceSwitcher.label/ })).toBeDisabled()
  })
})
