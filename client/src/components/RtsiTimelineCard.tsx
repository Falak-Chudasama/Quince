import React from 'react'
import {
  ShieldAlert,
  CheckCircle2,
  AlertCircle,
  Loader2,
} from 'lucide-react'
import { RtsiStep } from '../types/chat'

interface RtsiTimelineCardProps {
  steps: RtsiStep[]
  isLive?: boolean
}

export const RtsiTimelineCard: React.FC<RtsiTimelineCardProps> = ({
  steps,
  isLive = false,
}) => {
  if (!steps || steps.length === 0) return null

  const hasRunning = isLive && steps.some((s) => s.status === 'running')
  const hasWaiting = steps.some((s) => s.status === 'waiting')
  const hasError = steps.some((s) => s.status === 'error')
  const latest = steps[steps.length - 1]

  return (
    <div className="mb-2 inline-flex max-w-full items-center gap-2 rounded-full surface-card px-3 py-1 text-xs shadow-2xs">
      {hasRunning ? (
        <Loader2 className="h-3 w-3 shrink-0 text-quince-500 dark:text-quince-400 animate-spin" />
      ) : hasWaiting ? (
        <ShieldAlert className="h-3 w-3 shrink-0 text-quince-500 dark:text-quince-400" />
      ) : hasError ? (
        <AlertCircle className="h-3 w-3 shrink-0 text-rose-500" />
      ) : (
        <CheckCircle2 className="h-3 w-3 shrink-0 text-quince-leaf-dark dark:text-quince-leaf" />
      )}

      <span className="font-mono text-[10px] uppercase tracking-wider text-stone-500 dark:text-stone-400 shrink-0">
        RTSI
      </span>
      <span className="text-xs text-stone-700 dark:text-stone-300 truncate">
        {latest.detail || latest.label}
      </span>
    </div>
  )
}
