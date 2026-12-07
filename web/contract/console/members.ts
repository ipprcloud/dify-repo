import { type } from '@orpc/contract'
import { base } from '../base'

export const memberResetPasswordContract = base
  .route({
    path: '/workspaces/current/members/{memberId}/reset-password',
    method: 'POST',
  })
  .input(type<{ params: { memberId: string } }>())
  .output(type<{ password: string }>())
