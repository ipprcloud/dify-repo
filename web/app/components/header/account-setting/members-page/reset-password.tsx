'use client'

import type { Member } from '@/models/common'
import { useMutation } from '@tanstack/react-query'
import copy from 'copy-to-clipboard'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import Button from '@/app/components/base/button'
import Input from '@/app/components/base/input'
import {
  AlertDialog,
  AlertDialogActions,
  AlertDialogCancelButton,
  AlertDialogConfirmButton,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogTitle,
} from '@/app/components/base/ui/alert-dialog'
import { toast } from '@/app/components/base/ui/toast'
import { consoleQuery } from '@/service/client'

type Props = {
  member: Member
}

const ResetPasswordDialog = ({ member, onClose }: Props & { onClose: () => void }) => {
  const { t } = useTranslation()
  const resetPassword = useMutation(consoleQuery.workspaces.members.resetPassword.mutationOptions({
    // Passwords must not be retained in the mutation cache after closing the dialog.
    gcTime: 0,
    retry: false,
  }))
  const password = resetPassword.data?.password

  const handleCopy = () => {
    if (password && copy(password))
      toast.success(t('actionMsg.copySuccessfully', { ns: 'common' }))
    else
      toast.error(t('members.resetPasswordCopyError', { ns: 'common' }))
  }

  return (
    <AlertDialog
      open
      onOpenChange={(open) => {
        if (!open && !resetPassword.isPending)
          onClose()
      }}
    >
      <AlertDialogContent>
        <div className="px-6 pt-6">
          <AlertDialogTitle className="text-text-primary title-xl-semi-bold">
            {t(password ? 'members.resetPasswordSuccess' : 'members.resetPassword', { ns: 'common' })}
          </AlertDialogTitle>
          <AlertDialogDescription className="mt-2 text-text-secondary system-sm-regular">
            {t(password ? 'members.resetPasswordOnce' : 'members.resetPasswordConfirm', { ns: 'common', email: member.email })}
          </AlertDialogDescription>
          {password && (
            <div className="mt-4">
              <label htmlFor={`member-password-${member.id}`} className="mb-2 block text-text-secondary system-sm-medium">
                {t('members.newPassword', { ns: 'common' })}
              </label>
              {/* The API returns the actual password string. Do not base64-decode it. */}
              <Input id={`member-password-${member.id}`} value={password} readOnly autoComplete="off" />
            </div>
          )}
          {resetPassword.isError && (
            <p role="alert" className="mt-3 text-text-destructive system-sm-regular">
              {t('members.resetPasswordError', { ns: 'common' })}
            </p>
          )}
        </div>
        <AlertDialogActions>
          <AlertDialogCancelButton disabled={resetPassword.isPending}>
            {t(password ? 'operation.close' : 'operation.cancel', { ns: 'common' })}
          </AlertDialogCancelButton>
          {password
            ? <Button variant="primary" onClick={handleCopy}>{t('operation.copy', { ns: 'common' })}</Button>
            : (
                <AlertDialogConfirmButton
                  loading={resetPassword.isPending}
                  onClick={() => resetPassword.mutate({ params: { memberId: member.id } })}
                >
                  {t('members.resetPassword', { ns: 'common' })}
                </AlertDialogConfirmButton>
              )}
        </AlertDialogActions>
      </AlertDialogContent>
    </AlertDialog>
  )
}

const ResetPassword = ({ member }: Props) => {
  const { t } = useTranslation()
  const [open, setOpen] = useState(false)

  return (
    <>
      <Button size="small" variant="ghost" onClick={() => setOpen(true)}>
        {t('members.resetPassword', { ns: 'common' })}
      </Button>
      {open && <ResetPasswordDialog member={member} onClose={() => setOpen(false)} />}
    </>
  )
}

export default ResetPassword
