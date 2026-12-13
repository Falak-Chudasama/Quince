import React, { useState } from 'react'
import { X, RefreshCw, ShieldCheck, AlertTriangle, ExternalLink, Unplug } from 'lucide-react'
import {
  BasketSettings,
  GoogleWorkspaceStatus,
  SocketConnectionState,
  TelemetrySnapshot,
} from '../types/chat'

interface SettingsModalProps {
  open: boolean
  settings: BasketSettings
  connectionState: SocketConnectionState
  telemetry: TelemetrySnapshot
  googleStatus?: GoogleWorkspaceStatus | null
  googleBusy?: boolean
  onClose: () => void
  onUpdateSettings: (patch: Partial<BasketSettings>) => void
  onRefreshTelemetry: () => void
  onReconnectWs: () => void
  onRefreshGoogle?: () => void
  onConnectGoogle?: (action: 'connect' | 'reauthorize', includeOrgDirectory: boolean) => void
  onDisconnectGoogle?: () => void
  onToggleGoogleService?: (serviceId: string, enabled: boolean) => void
}

export const SettingsModal: React.FC<SettingsModalProps> = ({
  open,
  settings,
  connectionState,
  telemetry,
  googleStatus,
  googleBusy = false,
  onClose,
  onUpdateSettings,
  onRefreshTelemetry,
  onReconnectWs,
  onRefreshGoogle,
  onConnectGoogle,
  onDisconnectGoogle,
  onToggleGoogleService,
}) => {
  const [includeOrgDir, setIncludeOrgDir] = useState(false)
  if (!open) return null

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4">
      <div
        className="fixed inset-0 bg-stone-950/35 backdrop-blur-xs"
        onClick={onClose}
        aria-hidden="true"
      />
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Settings"
        className="relative z-10 w-full max-w-md rounded-3xl glass-panel border border-black/[0.08] dark:border-white/[0.12] shadow-glass p-5 animate-slide-up max-h-[85vh] overflow-y-auto"
      >
        <div className="flex items-center justify-between gap-2 pb-3 border-b border-black/[0.06] dark:border-white/[0.08]">
          <h2 className="font-display text-base font-semibold text-stone-950 dark:text-white">
            Settings
          </h2>
          <button
            type="button"
            onClick={onClose}
            className="p-1.5 rounded-xl text-stone-400 hover:text-stone-800 dark:hover:text-white"
            aria-label="Close settings"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="mt-4 space-y-4">
          {/* Compact Status Rows */}
          <div className="rounded-2xl surface-card p-3 space-y-2">
            <div className="flex items-center justify-between">
              <span className="font-mono text-[11px] uppercase tracking-wider text-stone-500 dark:text-stone-400">
                Status
              </span>
              <button
                type="button"
                onClick={() => {
                  onRefreshTelemetry()
                  onReconnectWs()
                }}
                className="btn-interactive inline-flex items-center gap-1 rounded-lg px-2 py-0.5 text-[11px] font-medium text-stone-600 dark:text-stone-300 hover:bg-black/[0.04] dark:hover:bg-white/[0.06]"
              >
                <RefreshCw className="h-3 w-3" />
                <span>Refresh</span>
              </button>
            </div>

            <div className="grid grid-cols-2 gap-x-4 gap-y-1.5 text-xs font-mono">
              <div className="flex items-center justify-between gap-2">
                <span className="text-stone-500 dark:text-stone-400">WS</span>
                <span
                  className={
                    connectionState === 'connected'
                      ? 'text-quince-leaf-dark dark:text-quince-leaf'
                      : 'text-quince-500'
                  }
                >
                  {connectionState}
                </span>
              </div>

              <div className="flex items-center justify-between gap-2">
                <span className="text-stone-500 dark:text-stone-400">Basket</span>
                <span
                  className={
                    telemetry.basketReachable
                      ? 'text-quince-leaf-dark dark:text-quince-leaf'
                      : 'text-stone-400'
                  }
                >
                  {telemetry.basketReachable ? 'online' : 'offline'}
                </span>
              </div>

              <div className="flex items-center justify-between gap-2">
                <span className="text-stone-500 dark:text-stone-400">Quince</span>
                <span
                  className={
                    telemetry.quinceReachable
                      ? 'text-quince-leaf-dark dark:text-quince-leaf'
                      : 'text-stone-400'
                  }
                >
                  {telemetry.quinceReachable ? 'online' : 'idle'}
                </span>
              </div>

              <div className="flex items-center justify-between gap-2">
                <span className="text-stone-500 dark:text-stone-400">Chrome</span>
                <span
                  className={
                    telemetry.bridgeConnected
                      ? 'text-quince-leaf-dark dark:text-quince-leaf'
                      : 'text-stone-400'
                  }
                >
                  {telemetry.bridgeConnected ? 'connected' : 'offline'}
                </span>
              </div>
            </div>
          </div>

          {/* Google Workspace Integration */}
          <div className="rounded-2xl surface-card p-3.5 space-y-3">
            <div className="flex items-center justify-between gap-2">
              <div>
                <div className="font-mono text-[11px] uppercase tracking-wider text-stone-500 dark:text-stone-400">
                  Google Workspace
                </div>
                <div className="text-xs font-semibold text-stone-900 dark:text-stone-100 mt-0.5 flex items-center gap-1.5">
                  {googleStatus?.status === 'connected' && !googleStatus?.needs_reauth ? (
                    <>
                      <ShieldCheck className="h-3.5 w-3.5 text-quince-leaf-dark dark:text-quince-leaf" />
                      <span>Connected</span>
                    </>
                  ) : googleStatus?.needs_reauth ? (
                    <>
                      <AlertTriangle className="h-3.5 w-3.5 text-amber-500" />
                      <span>Needs Reauthorization</span>
                    </>
                  ) : (
                    <span>Not Connected</span>
                  )}
                </div>
              </div>
              {onRefreshGoogle && (
                <button
                  type="button"
                  onClick={onRefreshGoogle}
                  disabled={googleBusy}
                  className="btn-interactive inline-flex items-center gap-1 rounded-lg px-2 py-0.5 text-[11px] font-medium text-stone-600 dark:text-stone-300 hover:bg-black/[0.04] dark:hover:bg-white/[0.06] disabled:opacity-40"
                >
                  <RefreshCw className="h-3 w-3" />
                  <span>Check</span>
                </button>
              )}
            </div>

            {googleStatus?.account?.email && (
              <div className="text-[11px] space-y-0.5 text-stone-600 dark:text-stone-300 font-mono">
                <div className="truncate">
                  Account: {googleStatus.account.email}
                  {googleStatus.account.name ? ` (${googleStatus.account.name})` : ''}
                </div>
                <div>
                  Token: {googleStatus.token_status} · Scopes: {googleStatus.granted_scopes.length}
                </div>
                {googleStatus.last_auth_at && (
                  <div className="truncate text-stone-400">
                    Last auth: {new Date(googleStatus.last_auth_at).toLocaleString()}
                  </div>
                )}
              </div>
            )}

            {googleStatus?.last_error && (
              <div className="rounded-xl bg-rose-500/10 border border-rose-500/25 px-2.5 py-1.5 text-[11px] text-rose-700 dark:text-rose-300">
                {googleStatus.last_error}
              </div>
            )}

            {googleStatus?.services && googleStatus.services.length > 0 && (
              <div className="space-y-1.5 pt-1 border-t border-black/[0.05] dark:border-white/[0.06]">
                {googleStatus.services.map((svc) => {
                  const badge =
                    svc.status === 'connected'
                      ? { label: 'Connected', cls: 'text-quince-leaf-dark dark:text-quince-leaf' }
                      : svc.status === 'needs_authorization'
                        ? { label: 'Needs auth', cls: 'text-amber-600 dark:text-amber-400' }
                        : svc.status === 'disabled'
                          ? { label: 'Disabled', cls: 'text-stone-400' }
                          : { label: 'Not linked', cls: 'text-stone-400' }
                  return (
                    <div
                      key={svc.id}
                      className="flex items-center justify-between gap-2 text-xs py-0.5"
                    >
                      <div className="min-w-0">
                        <span className="font-medium text-stone-800 dark:text-stone-200">
                          {svc.label}
                        </span>
                        <span className={`ml-2 font-mono text-[10px] ${badge.cls}`}>
                          {badge.label}
                        </span>
                      </div>
                      {onToggleGoogleService && (
                        <input
                          type="checkbox"
                          checked={svc.enabled}
                          disabled={googleBusy}
                          aria-label={`Toggle ${svc.label}`}
                          onChange={(e) => onToggleGoogleService(svc.id, e.target.checked)}
                          className="accent-quince-400 h-3.5 w-3.5 cursor-pointer"
                        />
                      )}
                    </div>
                  )
                })}
              </div>
            )}

            <label className="flex items-center gap-2 text-[11px] text-stone-600 dark:text-stone-300 cursor-pointer">
              <input
                type="checkbox"
                checked={includeOrgDir}
                onChange={(e) => setIncludeOrgDir(e.target.checked)}
                className="accent-quince-400 h-3.5 w-3.5"
              />
              <span>Include Workspace organization directory (read-only)</span>
            </label>

            <div className="flex flex-wrap items-center gap-2 pt-1">
              {(!googleStatus || googleStatus.status === 'disconnected') && onConnectGoogle && (
                <button
                  type="button"
                  disabled={googleBusy}
                  onClick={() => onConnectGoogle('connect', includeOrgDir)}
                  className="btn-interactive focus-ring inline-flex items-center gap-1.5 rounded-xl px-3 py-1.5 text-xs font-semibold bg-stone-900 text-white dark:bg-quince-400 dark:text-stone-950 hover:opacity-90 disabled:opacity-40"
                >
                  <ExternalLink className="h-3.5 w-3.5" />
                  <span>Connect Google Workspace</span>
                </button>
              )}

              {googleStatus && googleStatus.status !== 'disconnected' && onConnectGoogle && (
                <button
                  type="button"
                  disabled={googleBusy}
                  onClick={() => onConnectGoogle('reauthorize', includeOrgDir)}
                  className={`btn-interactive focus-ring inline-flex items-center gap-1.5 rounded-xl px-3 py-1.5 text-xs font-semibold ${
                    googleStatus.needs_reauth
                      ? 'bg-amber-500 text-stone-950 hover:bg-amber-400'
                      : 'border border-black/[0.08] dark:border-white/[0.12] bg-white dark:bg-stone-900 text-stone-700 dark:text-stone-200 hover:bg-stone-100 dark:hover:bg-stone-800'
                  } disabled:opacity-40`}
                >
                  <RefreshCw className="h-3.5 w-3.5" />
                  <span>Reauthorize</span>
                </button>
              )}

              {googleStatus && googleStatus.status !== 'disconnected' && onDisconnectGoogle && (
                <button
                  type="button"
                  disabled={googleBusy}
                  onClick={onDisconnectGoogle}
                  className="btn-interactive focus-ring inline-flex items-center gap-1.5 rounded-xl px-3 py-1.5 text-xs font-semibold border border-rose-500/25 text-rose-600 dark:text-rose-400 hover:bg-rose-500/10 disabled:opacity-40"
                >
                  <Unplug className="h-3.5 w-3.5" />
                  <span>Disconnect</span>
                </button>
              )}
            </div>
          </div>

          {/* Model Selection */}
          <div className="space-y-1.5">
            <label className="block text-xs font-semibold text-stone-700 dark:text-stone-200">
              Active Model
            </label>
            {telemetry.availableModels.length > 0 ? (
              <select
                value={settings.model || telemetry.activeModel}
                onChange={(e) => onUpdateSettings({ model: e.target.value })}
                className="w-full rounded-xl border border-black/[0.08] dark:border-white/[0.10] bg-white dark:bg-stone-900 px-3 py-2 text-xs font-mono text-stone-900 dark:text-stone-100 focus-ring"
              >
                {telemetry.availableModels.map((modelId) => (
                  <option key={modelId} value={modelId}>
                    {modelId}
                  </option>
                ))}
              </select>
            ) : (
              <input
                type="text"
                value={settings.model}
                onChange={(e) => onUpdateSettings({ model: e.target.value })}
                placeholder="Default Basket server model"
                className="w-full rounded-xl border border-black/[0.08] dark:border-white/[0.10] bg-white dark:bg-stone-900 px-3 py-2 text-xs font-mono text-stone-900 dark:text-stone-100 placeholder:text-stone-400 focus-ring"
              />
            )}
          </div>

          {/* Voice & Sampling */}
          <div className="grid grid-cols-2 gap-3">
            <div className="space-y-1.5">
              <label className="block text-xs font-semibold text-stone-700 dark:text-stone-200">
                TTS Voice
              </label>
              <div className="w-full rounded-xl border border-black/[0.08] dark:border-white/[0.10] bg-stone-100/70 dark:bg-stone-900 px-3 py-2 text-xs font-mono text-stone-800 dark:text-stone-200 flex items-center justify-between">
                <span>Jane</span>
                <span className="text-[10px] uppercase text-stone-400">Pocket TTS</span>
              </div>
            </div>

            <div className="space-y-1.5">
              <label className="block text-xs font-semibold text-stone-700 dark:text-stone-200">
                Temperature ({settings.temperature.toFixed(2)})
              </label>
              <input
                type="range"
                min={0}
                max={1}
                step={0.05}
                value={settings.temperature}
                onChange={(e) =>
                  onUpdateSettings({ temperature: parseFloat(e.target.value) })
                }
                className="w-full accent-quince-400 mt-2"
              />
            </div>
          </div>

          {/* Keyboard Shortcuts */}
          <div className="rounded-2xl surface-card p-3.5 text-xs space-y-1.5">
            <div className="font-mono text-[11px] uppercase tracking-wider text-stone-500 dark:text-stone-400 pb-1">
              Shortcuts
            </div>
            <div className="flex justify-between text-stone-600 dark:text-stone-300">
              <span>Send message</span>
              <kbd className="font-mono text-[11px]">Enter</kbd>
            </div>
            <div className="flex justify-between text-stone-600 dark:text-stone-300">
              <span>New line</span>
              <kbd className="font-mono text-[11px]">Shift + Enter</kbd>
            </div>
            <div className="flex justify-between text-stone-600 dark:text-stone-300">
              <span>Stop generation / speech</span>
              <kbd className="font-mono text-[11px]">Esc</kbd>
            </div>
            <div className="flex justify-between text-stone-600 dark:text-stone-300">
              <span>Voice input (tap or hold)</span>
              <kbd className="font-mono text-[11px]">Ctrl/Cmd + Q</kbd>
            </div>
            <div className="flex justify-between text-stone-600 dark:text-stone-300">
              <span>Quick search</span>
              <kbd className="font-mono text-[11px]">Ctrl/Cmd + K</kbd>
            </div>
            <div className="flex justify-between text-stone-600 dark:text-stone-300">
              <span>New chat</span>
              <kbd className="font-mono text-[11px]">Ctrl/Cmd + Shift + O</kbd>
            </div>
            <div className="flex justify-between text-stone-600 dark:text-stone-300">
              <span>Toggle sidebar</span>
              <kbd className="font-mono text-[11px]">Ctrl/Cmd + B</kbd>
            </div>
            <div className="flex justify-between text-stone-600 dark:text-stone-300">
              <span>Approve / Decline</span>
              <kbd className="font-mono text-[11px]">Y / N</kbd>
            </div>
          </div>
        </div>
      </div>
    </div>
  )
}
