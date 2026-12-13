import React, { useState, useEffect, useCallback, useRef } from 'react'
import { WifiOff, RefreshCw, ShieldAlert } from 'lucide-react'
import { ChatMessage, GoogleWorkspaceStatus, IntegrationAuthAlert, TelemetrySnapshot } from './types/chat'
import { useConversations } from './hooks/useConversations'
import { useSettings } from './hooks/useSettings'
import { useBasketSocket } from './hooks/useBasketSocket'
import {
  disconnectGoogleWorkspace,
  fetchGoogleWorkspaceStatus,
  fetchQuinceSharedState,
  fetchTelemetrySnapshot,
  fetchTtsAudio,
  startGoogleWorkspaceAuth,
  syncSharedConversations,
  toggleGoogleWorkspaceService,
  updateQuinceSharedState,
} from './api/basket'
import { useToast } from './context/ToastContext'
import { createId, isEditableElement } from './lib/utils'
import { Sidebar } from './components/Sidebar'
import { Navbar } from './components/Navbar'
import { WelcomeEmptyState } from './components/WelcomeEmptyState'
import { MessageThread } from './components/MessageThread'
import { ComposerDock } from './components/ComposerDock'
import { SearchModal } from './components/SearchModal'
import { SettingsModal } from './components/SettingsModal'

export const App: React.FC = () => {
  const { push } = useToast()
  const { settings, updateSettings } = useSettings()

  const {
    conversations,
    groupedConversations,
    activeId,
    activeConversation,
    setActiveId,
    startNewDraft,
    ensureConversation,
    appendMessage,
    updateMessage,
    truncateFromMessage,
    renameConversation,
    togglePinConversation,
    deleteConversation,
    hydrateFromServer,
    applyRemoteConversation,
    applyRemoteDeletion,
    revertRemoteTurnPlaceholders,
  } = useConversations()

  const [googleStatus, setGoogleStatus] = useState<GoogleWorkspaceStatus | null>(null)
  const [googleBusy, setGoogleBusy] = useState(false)
  const [authAlert, setAuthAlert] = useState<IntegrationAuthAlert | null>(null)

  const refreshGoogleStatus = useCallback(async () => {
    const gs = await fetchGoogleWorkspaceStatus()
    if (gs) setGoogleStatus(gs)
  }, [])

  const ensureRemoteTurnTarget = useCallback(
    (chatId?: string | null) => {
      const targetConv =
        (chatId ? conversations.find((c) => c.id === chatId) : null) ??
        activeConversation ??
        null
      const conv = targetConv ?? ensureConversation('Voice Session')
      if (targetConv && targetConv.id !== activeId) {
        setActiveId(targetConv.id, false)
      }
      const userMessageId = createId('msg')
      const assistantMessageId = createId('msg')
      const now = Date.now()
      appendMessage(conv.id, {
        id: userMessageId,
        role: 'user',
        content: 'Listening...',
        createdAt: now,
        metadata: { fromVoice: true },
      })
      appendMessage(conv.id, {
        id: assistantMessageId,
        role: 'assistant',
        content: '',
        createdAt: now + 1,
        isStreaming: true,
        rtsiSteps: [],
        spokenPhrases: [],
        metadata: { model: settings.model || undefined },
      })
      return {
        conversationId: conv.id,
        userMessageId,
        assistantMessageId,
      }
    },
    [
      activeConversation,
      activeId,
      appendMessage,
      conversations,
      ensureConversation,
      setActiveId,
      settings.model,
    ],
  )

  const {
    connectionState,
    turnState,
    isRecording,
    isAudioPlaying,
    bridgeConnected,
    micLevel,
    subscribeStreamingContent,
    getStreamingContent,
    sendText,
    sendAwaitUserAnswer,
    startVoice,
    stopVoice,
    cancelTurn,
    stopAudioPlayback,
    reconnectNow,
    sendSharedState,
  } = useBasketSocket({
    onAppendMessage: appendMessage,
    onUpdateMessage: updateMessage,
    onNotifyError: (msg) => push('error', msg),
    onIntegrationAuthRequired: (alert) => {
      setAuthAlert(alert)
      push('error', alert.message)
      void refreshGoogleStatus()
    },
    onRemoteStateUpdated: (remote) => {
      if (typeof remote.cloud === 'boolean') {
        updateSettings({ cloud: remote.cloud })
      }
      if ('active_chat_id' in remote) {
        setActiveId(remote.active_chat_id ?? null, false)
      }
    },
    onRemoteConversationUpdated: ({ conversation, active_chat_id }) => {
      applyRemoteConversation(conversation, active_chat_id)
    },
    onRemoteConversationDeleted: ({ chat_id, active_chat_id }) => {
      applyRemoteDeletion(chat_id, active_chat_id)
    },
    onEnsureRemoteTurnTarget: ensureRemoteTurnTarget,
    onRevertRemoteTurnPlaceholders: revertRemoteTurnPlaceholders,
  })

  const [sidebarOpen, setSidebarOpen] = useState<boolean>(() =>
    typeof window !== 'undefined' ? window.innerWidth >= 1024 : true,
  )
  const [searchOpen, setSearchOpen] = useState(false)
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [prefillPrompt, setPrefillPrompt] = useState<string | undefined>(undefined)
  const [speakingMessageId, setSpeakingMessageId] = useState<string | null>(null)
  const messageAudioRef = useRef<HTMLAudioElement | null>(null)
  const ctrlQDownAtRef = useRef<number | null>(null)

  const [telemetry, setTelemetry] = useState<TelemetrySnapshot>({
    basketReachable: false,
    quinceReachable: false,
    bridgeConnected: false,
    availableModels: [],
    activeModel: settings.model || '',
    lastCheckedAt: 0,
  })

  const refreshTelemetry = useCallback(async () => {
    const snap = await fetchTelemetrySnapshot(settings.model)
    setTelemetry(snap)
  }, [settings.model])

  const handleConnectGoogle = useCallback(
    async (action: 'connect' | 'reauthorize', includeOrgDirectory: boolean) => {
      setGoogleBusy(true)
      try {
        const res = await startGoogleWorkspaceAuth({ action, includeOrgDirectory })
        if (res.authUrl && typeof window !== 'undefined') {
          window.location.assign(res.authUrl)
        } else {
          push('error', res.error || 'Could not start Google Workspace authorization.')
        }
      } finally {
        setGoogleBusy(false)
      }
    },
    [push],
  )

  const handleDisconnectGoogle = useCallback(async () => {
    setGoogleBusy(true)
    try {
      const next = await disconnectGoogleWorkspace()
      if (next) {
        setGoogleStatus(next)
        setAuthAlert(null)
        push('info', 'Disconnected Google Workspace.')
      }
    } finally {
      setGoogleBusy(false)
    }
  }, [push])

  const handleToggleGoogleService = useCallback(
    async (serviceId: string, enabled: boolean) => {
      setGoogleBusy(true)
      try {
        const next = await toggleGoogleWorkspaceService(serviceId, enabled)
        if (next) setGoogleStatus(next)
      } finally {
        setGoogleBusy(false)
      }
    },
    [],
  )

  const handleUpdateSettings = useCallback(
    (patch: Parameters<typeof updateSettings>[0]) => {
      updateSettings(patch)
      if ('cloud' in patch && typeof patch.cloud === 'boolean') {
        void updateQuinceSharedState({ cloud: patch.cloud })
        sendSharedState({ cloud: patch.cloud })
      }
    },
    [sendSharedState, updateSettings],
  )

  useEffect(() => {
    void refreshTelemetry()
    void refreshGoogleStatus()
    void (async () => {
      const remote = await fetchQuinceSharedState()
      if (remote) {
        updateSettings({ cloud: Boolean(remote.cloud) })
        const synced = await syncSharedConversations(conversations)
        if (synced) {
          hydrateFromServer(synced.conversations, remote.active_chat_id ?? synced.active_chat_id)
        } else {
          hydrateFromServer(remote.conversations, remote.active_chat_id)
        }
      }
    })()
    const timer = window.setInterval(() => {
      void refreshTelemetry()
    }, 30000)
    return () => window.clearInterval(timer)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  useEffect(() => {
    if (typeof window === 'undefined') return
    const params = new URLSearchParams(window.location.search)
    const gState = params.get('google_auth')
    if (!gState) return
    if (gState === 'connected') {
      push('success', 'Google Workspace connected cleanly.')
      setAuthAlert(null)
    } else if (gState === 'cancelled') {
      push('info', 'Google Workspace authorization cancelled.')
    } else if (gState === 'error') {
      const reason = params.get('reason') || 'auth_failed'
      push('error', `Google authorization failed (${reason}).`)
    }
    void refreshGoogleStatus()
    params.delete('google_auth')
    params.delete('reason')
    const nextSearch = params.toString()
    const nextUrl = `${window.location.pathname}${nextSearch ? `?${nextSearch}` : ''}${window.location.hash}`
    window.history.replaceState({}, '', nextUrl)
  }, [push, refreshGoogleStatus])

  const stopMessagePlayback = useCallback(() => {
    if (messageAudioRef.current) {
      messageAudioRef.current.pause()
      messageAudioRef.current = null
    }
    setSpeakingMessageId(null)
  }, [])

  const handleToggleSpeakMessage = useCallback(
    async (message: ChatMessage) => {
      if (speakingMessageId === message.id) {
        stopMessagePlayback()
        return
      }
      stopMessagePlayback()
      setSpeakingMessageId(message.id)

      const { blob, error } = await fetchTtsAudio(message.content, 'jane')
      if (!blob) {
        setSpeakingMessageId((curr) => (curr === message.id ? null : curr))
        push('error', error || 'Basket TTS is unavailable.')
        return
      }

      const url = URL.createObjectURL(blob)
      const audio = new Audio(url)
      messageAudioRef.current = audio
      audio.onended = () => {
        URL.revokeObjectURL(url)
        setSpeakingMessageId((curr) => (curr === message.id ? null : curr))
      }
      audio.onerror = () => {
        URL.revokeObjectURL(url)
        setSpeakingMessageId((curr) => (curr === message.id ? null : curr))
        push('error', 'Failed to play Basket TTS audio.')
      }
      try {
        await audio.play()
      } catch (playErr) {
        URL.revokeObjectURL(url)
        setSpeakingMessageId((curr) => (curr === message.id ? null : curr))
        push(
          'error',
          playErr instanceof Error
            ? `Audio playback failed: ${playErr.message}`
            : 'Audio playback was blocked.',
        )
      }
    },
    [push, speakingMessageId, stopMessagePlayback],
  )

  const isSpeaking =
    isAudioPlaying || speakingMessageId !== null || turnState.phase === 'speaking'

  const stopAllSpeaking = useCallback(() => {
    stopMessagePlayback()
    stopAudioPlayback()
  }, [stopAudioPlayback, stopMessagePlayback])

  const handleCancelAll = useCallback(() => {
    stopMessagePlayback()
    stopAudioPlayback()
    if (turnState.phase !== 'idle' || isRecording) {
      cancelTurn()
    }
  }, [cancelTurn, isRecording, stopAudioPlayback, stopMessagePlayback, turnState.phase])

  const handleSendText = useCallback(
    (text: string) => {
      stopAllSpeaking()
      const conv = ensureConversation(text)
      void sendText(text, conv.id, conv.messages, settings)
    },
    [ensureConversation, sendText, settings, stopAllSpeaking],
  )

  const handleStartVoice = useCallback(() => {
    stopAllSpeaking()
    const conv = ensureConversation('Voice Session')
    void startVoice(conv.id, conv.messages, settings)
  }, [ensureConversation, settings, startVoice, stopAllSpeaking])

  const handleStopVoice = useCallback(() => {
    stopVoice()
  }, [stopVoice])

  const handleEditAndResend = useCallback(
    (messageId: string, newContent: string) => {
      if (!activeConversation) return
      const idx = activeConversation.messages.findIndex((m) => m.id === messageId)
      if (idx === -1) return
      const priorHistory = activeConversation.messages.slice(0, idx)
      truncateFromMessage(activeConversation.id, messageId)
      void sendText(newContent, activeConversation.id, priorHistory, settings)
    },
    [activeConversation, sendText, settings, truncateFromMessage],
  )

  const handleRegenerate = useCallback(
    (assistantMessageId: string) => {
      if (!activeConversation) return
      const idx = activeConversation.messages.findIndex(
        (m) => m.id === assistantMessageId,
      )
      if (idx <= 0) return
      let userIdx = -1
      for (let i = idx - 1; i >= 0; i -= 1) {
        if (activeConversation.messages[i].role === 'user') {
          userIdx = i
          break
        }
      }
      if (userIdx === -1) return
      const userPrompt = activeConversation.messages[userIdx]
      const priorHistory = activeConversation.messages.slice(0, userIdx)
      truncateFromMessage(activeConversation.id, userPrompt.id)
      void sendText(userPrompt.content, activeConversation.id, priorHistory, settings)
    },
    [activeConversation, sendText, settings, truncateFromMessage],
  )

  const handleNewChat = useCallback(() => {
    stopMessagePlayback()
    startNewDraft()
    if (typeof window !== 'undefined' && window.innerWidth < 1024) {
      setSidebarOpen(false)
    }
  }, [startNewDraft, stopMessagePlayback])

  // Global keyboard shortcuts (Ctrl+Q, Ctrl+K, Ctrl+Shift+O, Ctrl+B, Esc, Y/N confirmations)
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      const mod = e.ctrlKey || e.metaKey
      if (mod && !e.shiftKey && !e.altKey && (e.key.toLowerCase() === 'q' || e.code === 'KeyQ')) {
        e.preventDefault()
        if (e.repeat) return
        if (isRecording) {
          ctrlQDownAtRef.current = null
          handleStopVoice()
        } else {
          ctrlQDownAtRef.current = Date.now()
          handleStartVoice()
        }
        return
      }
      if (mod && e.key.toLowerCase() === 'k') {
        e.preventDefault()
        setSearchOpen((prev) => !prev)
        return
      }
      if (mod && e.shiftKey && e.key.toLowerCase() === 'o') {
        e.preventDefault()
        handleNewChat()
        return
      }
      if (mod && e.key.toLowerCase() === 'b') {
        e.preventDefault()
        setSidebarOpen((prev) => !prev)
        return
      }
      if (e.key === 'Escape') {
        if (searchOpen) {
          setSearchOpen(false)
          return
        }
        if (settingsOpen) {
          setSettingsOpen(false)
          return
        }
        if (turnState.phase !== 'idle' || isRecording || isSpeaking) {
          e.preventDefault()
          handleCancelAll()
        }
        return
      }

      // Y/N quick approval shortcuts during confirmation prompts when not typing in an input
      if (
        !mod &&
        !e.altKey &&
        turnState.phase === 'awaiting_user' &&
        turnState.awaitUser?.kind === 'confirmation' &&
        turnState.awaitUser.status === 'pending' &&
        !isEditableElement(e.target)
      ) {
        const lower = e.key.toLowerCase()
        if (lower === 'y') {
          e.preventDefault()
          sendAwaitUserAnswer('yes')
        } else if (lower === 'n') {
          e.preventDefault()
          sendAwaitUserAnswer('no')
        }
      }
    }

    const onKeyUp = (e: KeyboardEvent) => {
      if (ctrlQDownAtRef.current === null) return
      if (
        e.key.toLowerCase() === 'q' ||
        e.code === 'KeyQ' ||
        e.key === 'Control' ||
        e.key === 'Meta'
      ) {
        const heldMs = Date.now() - ctrlQDownAtRef.current
        ctrlQDownAtRef.current = null
        if (heldMs >= 350 && isRecording) {
          handleStopVoice()
        }
      }
    }

    window.addEventListener('keydown', onKeyDown)
    window.addEventListener('keyup', onKeyUp)
    return () => {
      window.removeEventListener('keydown', onKeyDown)
      window.removeEventListener('keyup', onKeyUp)
    }
  }, [
    handleCancelAll,
    handleNewChat,
    handleStartVoice,
    handleStopVoice,
    isRecording,
    isSpeaking,
    searchOpen,
    sendAwaitUserAnswer,
    settingsOpen,
    turnState.awaitUser,
    turnState.phase,
  ])

  const messages = activeConversation?.messages ?? []
  const activeTitle = activeConversation?.title || 'New Chat'

  return (
    <div className="h-screen w-screen overflow-hidden flex bg-[#F8F9F5] dark:bg-[#121310] text-stone-900 dark:text-[#F3F4F1]">
      <Sidebar
        open={sidebarOpen}
        groups={groupedConversations}
        activeId={activeId}
        onCloseMobile={() => setSidebarOpen(false)}
        onSelectConversation={(id) => {
          setActiveId(id)
          if (typeof window !== 'undefined' && window.innerWidth < 1024) {
            setSidebarOpen(false)
          }
        }}
        onNewChat={handleNewChat}
        onOpenSearch={() => setSearchOpen(true)}
        onTogglePin={togglePinConversation}
        onRename={renameConversation}
        onDelete={(id) => {
          deleteConversation(id)
        }}
      />

      <main className="relative flex-1 min-w-0 flex flex-col h-full">
        <Navbar
          title={activeTitle}
          canRenameTitle={Boolean(activeConversation)}
          sidebarOpen={sidebarOpen}
          connectionState={connectionState}
          turnPhase={turnState.phase}
          isSpeaking={isSpeaking}
          onToggleSidebar={() => {
            setSidebarOpen((prev) => !prev)
          }}
          onRenameTitle={(nextTitle) => {
            if (activeConversation) renameConversation(activeConversation.id, nextTitle)
          }}
          onStopSpeaking={() => {
            stopAllSpeaking()
          }}
          onOpenSettings={() => setSettingsOpen(true)}
          onReconnect={reconnectNow}
        />

        {connectionState === 'disconnected' && (
          <div className="px-4 py-2 bg-stone-200/75 dark:bg-stone-900/90 border-b border-black/[0.06] dark:border-white/[0.08] flex items-center justify-between gap-2 text-xs">
            <div className="flex items-center gap-2 text-stone-700 dark:text-stone-300">
              <WifiOff className="h-3.5 w-3.5 text-rose-500 shrink-0" />
              <span>Offline — reconnecting…</span>
            </div>
            <button
              type="button"
              onClick={reconnectNow}
              className="btn-interactive focus-ring inline-flex items-center gap-1 rounded-lg px-2.5 py-1 text-[11px] font-semibold bg-white dark:bg-stone-800 border border-black/[0.08] dark:border-white/[0.10] shrink-0"
            >
              <RefreshCw className="h-3 w-3" />
              <span>Retry</span>
            </button>
          </div>
        )}

        {authAlert && (
          <div className="px-4 py-2 bg-amber-500/15 dark:bg-amber-500/10 border-b border-amber-500/25 flex items-center justify-between gap-2 text-xs">
            <div className="flex items-center gap-2 text-stone-800 dark:text-stone-200 min-w-0">
              <ShieldAlert className="h-3.5 w-3.5 text-amber-500 shrink-0" />
              <span className="truncate">{authAlert.message}</span>
            </div>
            <div className="flex items-center gap-1.5 shrink-0">
              <button
                type="button"
                onClick={() => void handleConnectGoogle('reauthorize', false)}
                className="btn-interactive focus-ring inline-flex items-center gap-1 rounded-lg px-2.5 py-1 text-[11px] font-semibold bg-amber-500 text-stone-950 hover:bg-amber-400"
              >
                Reauthorize
              </button>
              <button
                type="button"
                onClick={() => setSettingsOpen(true)}
                className="btn-interactive focus-ring inline-flex items-center gap-1 rounded-lg px-2.5 py-1 text-[11px] font-semibold bg-white dark:bg-stone-800 border border-black/[0.08] dark:border-white/[0.10]"
              >
                Open Settings
              </button>
            </div>
          </div>
        )}

        <div className="relative flex-1 min-h-0 flex flex-col">
          {messages.length === 0 ? (
            <div className="flex-1 overflow-y-auto pb-36 flex flex-col">
              <WelcomeEmptyState
                connectionState={connectionState}
                activeModel={settings.model || telemetry.activeModel}
                onSelectPrompt={(prompt) => setPrefillPrompt(prompt)}
              />
            </div>
          ) : (
            <MessageThread
              messages={messages}
              turnPhase={turnState.phase}
              isRecording={isRecording}
              speakingMessageId={speakingMessageId}
              subscribeStreamingContent={subscribeStreamingContent}
              getStreamingContent={getStreamingContent}
              onCopy={() => push('success', 'Copied to clipboard', 1800)}
              onEditAndResend={handleEditAndResend}
              onRegenerate={handleRegenerate}
              onToggleSpeakMessage={(msg) => void handleToggleSpeakMessage(msg)}
              onAnswerAwaitUser={(ans) => {
                sendAwaitUserAnswer(ans)
              }}
              onStartVoiceReply={handleStartVoice}
              onStopVoiceReply={handleStopVoice}
            />
          )}

          <ComposerDock
            turnPhase={turnState.phase}
            isRecording={isRecording}
            isSpeaking={isSpeaking}
            bridgeConnected={bridgeConnected ?? telemetry.bridgeConnected}
            micLevel={micLevel}
            transcriptPreview={turnState.transcriptPreview}
            settings={settings}
            prefillPrompt={prefillPrompt}
            onConsumePrefill={() => setPrefillPrompt(undefined)}
            onUpdateSettings={handleUpdateSettings}
            onSendText={handleSendText}
            onStartVoice={handleStartVoice}
            onStopVoice={handleStopVoice}
            onStopSpeaking={stopAllSpeaking}
            onCancelTurn={handleCancelAll}
          />
        </div>
      </main>

      <SearchModal
        open={searchOpen}
        conversations={conversations}
        onClose={() => setSearchOpen(false)}
        onSelect={(id) => {
          setActiveId(id)
        }}
      />

      <SettingsModal
        open={settingsOpen}
        settings={settings}
        connectionState={connectionState}
        telemetry={telemetry}
        googleStatus={googleStatus}
        googleBusy={googleBusy}
        onClose={() => setSettingsOpen(false)}
        onUpdateSettings={handleUpdateSettings}
        onRefreshTelemetry={() => void refreshTelemetry()}
        onReconnectWs={reconnectNow}
        onRefreshGoogle={() => void refreshGoogleStatus()}
        onConnectGoogle={(action, incDir) => void handleConnectGoogle(action, incDir)}
        onDisconnectGoogle={() => void handleDisconnectGoogle()}
        onToggleGoogleService={(svcId, en) => void handleToggleGoogleService(svcId, en)}
      />
    </div>
  )
}

export default App
