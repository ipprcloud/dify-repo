import type { IWorkspace } from '@/models/common'
import { type } from '@orpc/contract'
import { base } from '../base'

export const switchWorkspaceContract = base
  .route({ path: '/workspaces/switch', method: 'POST' })
  .input(type<{ body: { tenant_id: string } }>())
  .output(type<{ result: string, new_tenant: IWorkspace }>())
