import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, renderHook, waitFor } from '@testing-library/react'
import { useSwitchWorkspace } from '../use-switch-workspace'

const { request } = vi.hoisted(() => ({ request: vi.fn() }))
vi.mock('../client', () => ({
  consoleQuery: { workspaces: { switch: {
    mutationOptions: (options: object) => ({ mutationFn: request, ...options }),
  } } },
}))

it('clears old tenant cache and still invokes the navigation callback', async () => {
  request.mockResolvedValue({ result: 'success' })
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  client.setQueryData(['apps'], [{ name: 'Old tenant private app' }])
  const onSuccess = vi.fn()
  const wrapper = ({ children }: { children: React.ReactNode }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>
  const { result } = renderHook(() => useSwitchWorkspace(), { wrapper })
  act(() => result.current.mutate({ body: { tenant_id: 'two' } }, { onSuccess }))
  await waitFor(() => expect(onSuccess).toHaveBeenCalled())
  expect(client.getQueryData(['apps'])).toBeUndefined()
})
