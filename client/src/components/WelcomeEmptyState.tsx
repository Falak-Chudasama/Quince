import React from 'react'
import { Globe, Terminal, Sparkles, BrainCircuit } from 'lucide-react'
import { QuinceLogo } from './QuinceLogo'
import { SocketConnectionState } from '../types/chat'

interface WelcomeEmptyStateProps {
  connectionState?: SocketConnectionState
  activeModel?: string
  onSelectPrompt: (prompt: string) => void
}

const SUGGESTIONS = [
  {
    title: 'Open Amazon in Chrome',
    prompt: 'Open Amazon in Chrome and search for wireless mechanical keyboards under $100',
    icon: Globe,
  },
  {
    title: 'Check active apps',
    prompt: 'Check what applications and active tasks are currently running on my desktop',
    icon: Terminal,
  },
  {
    title: 'Summarize recent notes',
    prompt: 'Summarize the key decisions from our recent notes and conversations',
    icon: BrainCircuit,
  },
  {
    title: 'Redis vs WebSockets',
    prompt: 'Help me compare pros and cons of Redis Streams vs WebSockets for real-time telemetry',
    icon: Sparkles,
  },
]

export const WelcomeEmptyState: React.FC<WelcomeEmptyStateProps> = ({
  onSelectPrompt,
}) => {
  return (
    <div className="flex-1 flex flex-col items-center justify-center px-4 py-10">
      <div className="w-full max-w-xl mx-auto flex flex-col items-center text-center">
        <div className="relative mb-4">
          <div
            className="absolute -inset-4 rounded-full bg-quince-400/20 blur-xl pointer-events-none"
            aria-hidden="true"
          />
          <div className="relative h-14 w-14 rounded-3xl surface-card shadow-soft flex items-center justify-center">
            <QuinceLogo size="lg" breathing />
          </div>
        </div>

        <h1 className="font-display text-2xl sm:text-3xl font-semibold tracking-tight text-stone-950 dark:text-white">
          Quince
        </h1>

        <div className="mt-7 grid grid-cols-1 sm:grid-cols-2 gap-2.5 w-full text-left">
          {SUGGESTIONS.map((item) => {
            const Icon = item.icon
            return (
              <button
                key={item.title}
                type="button"
                onClick={() => onSelectPrompt(item.prompt)}
                className="btn-interactive focus-ring group rounded-2xl surface-card px-3.5 py-3 hover:border-quince-400/50 dark:hover:border-quince-400/40 hover:shadow-soft transition text-left"
              >
                <div className="flex items-center gap-3">
                  <span className="h-7 w-7 rounded-xl bg-stone-100 dark:bg-stone-850 flex items-center justify-center shrink-0 text-stone-600 dark:text-stone-300 group-hover:bg-quince-100 dark:group-hover:bg-quince-400/15 group-hover:text-quince-600 dark:group-hover:text-quince-300 transition">
                    <Icon className="h-3.5 w-3.5" />
                  </span>
                  <span className="text-xs font-medium text-stone-800 dark:text-stone-200 truncate">
                    {item.title}
                  </span>
                </div>
              </button>
            )
          })}
        </div>
      </div>
    </div>
  )
}
