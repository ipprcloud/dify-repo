import { useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from '@/app/components/base/ui/dropdown-menu'
import { toast } from '@/app/components/base/ui/toast'
import { useAppContext } from '@/context/app-context'
import { useWorkspacesContext } from '@/context/workspace-context'
import { useSwitchWorkspace } from '@/service/use-switch-workspace'
import { cn } from '@/utils/classnames'
import { basePath } from '@/utils/var'

const WorkplaceSelector = () => {
  const { t } = useTranslation()
  const { workspaces } = useWorkspacesContext()
  const { currentWorkspace: workspaceInfo } = useAppContext()
  const currentWorkspace = workspaces.find(workspace => workspace.current)
  const { mutate } = useSwitchWorkspace()
  const switchingRef = useRef(false)
  const [switchingId, setSwitchingId] = useState<string | null>(null)
  const label = t('workspaceSwitcher.label', { ns: 'common' })
  const name = currentWorkspace?.name || t('workspaceSwitcher.unnamed', { ns: 'common' })
  const role = workspaceInfo?.role
  const roleLabel = role ? t(`workspaceSwitcher.role.${role}`, { ns: 'common' }) : ''

  const handleSwitch = (id: string) => {
    if (switchingRef.current || currentWorkspace?.id === id)
      return
    switchingRef.current = true
    setSwitchingId(id)
    mutate({ body: { tenant_id: id } }, {
      onSuccess: () => {
        // Leave old app-specific URLs and rebuild every tenant-bound provider.
        window.location.assign(`${window.location.origin}${basePath}/apps`)
      },
      onError: () => {
        switchingRef.current = false
        setSwitchingId(null)
        toast.error(t('workspaceSwitcher.failed', { ns: 'common' }))
      },
    })
  }

  return (
    <DropdownMenu>
      <DropdownMenuTrigger
        disabled={workspaces.length === 0 || switchingId !== null}
        aria-label={`${label}: ${name}`}
        aria-busy={switchingId !== null}
        className="flex min-h-11 min-w-0 items-center gap-2 rounded-xl px-2 text-left hover:bg-state-base-hover focus-visible:outline focus-visible:outline-2 focus-visible:outline-text-accent disabled:cursor-wait"
      >
        <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-components-icon-bg-blue-solid text-text-accent">
          {switchingId ? <span className="i-ri-loader-4-line h-4 w-4 animate-spin" aria-hidden /> : <span className="i-ri-building-2-line h-4 w-4" aria-hidden />}
        </span>
        <span className="min-w-0">
          <span className="block text-xs text-text-tertiary">{switchingId ? t('workspaceSwitcher.switching', { ns: 'common' }) : label}</span>
          <span className="block max-w-[160px] truncate text-sm font-medium text-text-secondary max-[800px]:max-w-[100px]" title={name}>{name}</span>
        </span>
        <span className="i-ri-arrow-down-s-line h-4 w-4 shrink-0 text-text-tertiary" aria-hidden />
      </DropdownMenuTrigger>
      <DropdownMenuContent placement="bottom-start" popupClassName="w-[min(340px,calc(100vw-24px))] p-1">
        <div className="border-b border-divider-subtle px-3 py-3">
          <div className="text-sm font-semibold text-text-primary">{label}</div>
          <p className="mt-1 text-xs leading-5 text-text-tertiary">{t('workspaceSwitcher.description', { ns: 'common' })}</p>
        </div>
        <div className="max-h-[320px] overflow-y-auto py-1">
          {workspaces.map(workspace => (
            <DropdownMenuItem
              key={workspace.id}
              disabled={switchingId !== null || workspace.current}
              onClick={() => handleSwitch(workspace.id)}
              className={cn('min-h-14 gap-2 px-3', workspace.current && 'bg-state-accent-hover')}
            >
              <span className="i-ri-building-2-line h-5 w-5 shrink-0 text-text-tertiary" aria-hidden />
              <span className="min-w-0 flex-1">
                <span className="block truncate text-sm font-medium" title={workspace.name}>{workspace.name || t('workspaceSwitcher.unnamed', { ns: 'common' })}</span>
                {workspace.current && roleLabel && <span className="block text-xs text-text-tertiary">{roleLabel}</span>}
              </span>
              {workspace.current && (
                <span className="flex shrink-0 items-center gap-1 text-xs text-text-accent">
                  <span className="i-ri-check-line h-4 w-4" aria-hidden />
                  {t('workspaceSwitcher.current', { ns: 'common' })}
                </span>
              )}
            </DropdownMenuItem>
          ))}
        </div>
        {workspaces.length === 1 && <p className="border-t border-divider-subtle px-3 py-2 text-xs leading-5 text-text-tertiary">{t('workspaceSwitcher.single', { ns: 'common' })}</p>}
      </DropdownMenuContent>
    </DropdownMenu>
  )
}

export default WorkplaceSelector
