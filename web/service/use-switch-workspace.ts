import { useMutation, useQueryClient } from '@tanstack/react-query'
import { consoleQuery } from './client'

export const useSwitchWorkspace = () => {
  const queryClient = useQueryClient()
  return useMutation(consoleQuery.workspaces.switch.mutationOptions({
    onSuccess: async () => {
      // Tenant-bound keys are not uniformly scoped by tenant ID. Cancel old
      // requests before clearing cached data and reloading the workspace shell.
      await queryClient.cancelQueries()
      queryClient.clear()
    },
  }))
}
