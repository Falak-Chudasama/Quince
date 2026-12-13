import { useState, useEffect, useRef, useReducer, useCallback } from 'react'
import {
  BasketSettings,
  ChatMessage,
  Conversation,
  IntegrationAuthAlert,
  SocketConnectionState,
  TurnPhase,
} from '../types/chat'
import { BASKET_WS_URL } from '../api/config'
import { streamTextChatSse } from '../api/basket'
import {
  MicCaptureController,
  PcmStreamPlayer,
  startMicCapture,
} from '../api/audio'
import {
  INITIAL_TURN_STATE,
  IncomingBasketEvent,
  turnRuntimeReducer,
} from '../api/basketSocketState'
import { createId } from '../lib/utils'

export interface StreamingPayload {
  messageId: string
  content: string
}

interface UseBasketSocketOptions {
  onAppendMessage: (conversationId: string, message: ChatMessage) => void
  onUpdateMessage: (
    conversationId: string,
    messageId: string,
    updater: (msg: ChatMessage) => ChatMessage,
  ) => void
  onNotifyError?: (message: string) => void
  onIntegrationAuthRequired?: (alert: IntegrationAuthAlert) => void
  onRemoteStateUpdated?: (state: { cloud?: boolean; active_chat_id?: string | null }) => void
  onRemoteConversationUpdated?: (payload: {
    conversation: Conversation
    active_chat_id?: string | null
    source?: string
  }) => void
  onRemoteConversationDeleted?: (payload: { chat_id: string; active_chat_id?: string | null }) => void
  onEnsureRemoteTurnTarget?: (chatId?: string | null) => {
    conversationId: string
    userMessageId: string
    assistantMessageId: string
  } | null
  onRevertRemoteTurnPlaceholders?: (conversationId: string, messageIds: string[]) => void
}

export function useBasketSocket({
  onAppendMessage,
  onUpdateMessage,
  onNotifyError,
  onIntegrationAuthRequired,
  onRemoteStateUpdated,
  onRemoteConversationUpdated,
  onRemoteConversationDeleted,
  onEnsureRemoteTurnTarget,
  onRevertRemoteTurnPlaceholders,
}: UseBasketSocketOptions) {
  const [connectionState, setConnectionState] =
    useState<SocketConnectionState>('connecting')
  const [turnState, dispatch] = useReducer(turnRuntimeReducer, INITIAL_TURN_STATE)
  const [micLevel, setMicLevel] = useState(0)
  const [isRecording, setIsRecording] = useState(false)
  const [isAudioPlaying, setIsAudioPlaying] = useState(false)
  const [bridgeConnected, setBridgeConnected] = useState<boolean | null>(null)

  // Keep latest callbacks in a ref so connect/useEffect never tear down the WS on re-render.
  const callbacksRef = useRef<UseBasketSocketOptions>({
    onAppendMessage,
    onUpdateMessage,
    onNotifyError,
    onIntegrationAuthRequired,
    onRemoteStateUpdated,
    onRemoteConversationUpdated,
    onRemoteConversationDeleted,
    onEnsureRemoteTurnTarget,
    onRevertRemoteTurnPlaceholders,
  })
  callbacksRef.current = {
    onAppendMessage,
    onUpdateMessage,
    onNotifyError,
    onIntegrationAuthRequired,
    onRemoteStateUpdated,
    onRemoteConversationUpdated,
    onRemoteConversationDeleted,
    onEnsureRemoteTurnTarget,
    onRevertRemoteTurnPlaceholders,
  }

  const wsRef = useRef<WebSocket | null>(null)
  const reconnectAttemptRef = useRef(0)
  const reconnectTimerRef = useRef<number | null>(null)
  const pingTimerRef = useRef<number | null>(null)
  const lastActivityRef = useRef<number>(Date.now())
  const connectRef = useRef<() => void>(() => {})
  const connectingWaitersRef = useRef<Array<(ok: boolean) => void>>([])
  const micRef = useRef<MicCaptureController | null>(null)
  const sseAbortRef = useRef<AbortController | null>(null)
  const playerRef = useRef<PcmStreamPlayer | null>(null)
  const acceptAudioRef = useRef(true)
  const streamingContentRef = useRef<StreamingPayload | null>(null)
  const streamingListenersRef = useRef<Set<(payload: StreamingPayload | null) => void>>(new Set())
  const rafFlushRef = useRef<number | null>(null)
  const turnStateRef = useRef(turnState)
  const voiceAttemptIdRef = useRef(0)
  const wsStreamReadyRef = useRef(false)
  const pendingAudioChunksRef = useRef<ArrayBuffer[]>([])
  const pendingStopVoiceRef = useRef(false)
  const voiceTurnTargetRef = useRef<{
    conversationId: string
    userMessageId: string | null
    assistantMessageId: string
    awaitingReply: boolean
    gotTranscript: boolean
  } | null>(null)
  const remoteNativeTurnRef = useRef<{
    conversationId: string
    userMessageId: string
    assistantMessageId: string
    gotTranscript: boolean
  } | null>(null)
  const mountedRef = useRef(true)

  const cleanupVoiceCapture = useCallback((invalidateAttempt = true) => {
    if (invalidateAttempt) {
      voiceAttemptIdRef.current += 1
    }
    wsStreamReadyRef.current = false
    pendingStopVoiceRef.current = false
    pendingAudioChunksRef.current = []
    micRef.current?.stop()
    micRef.current = null
    setIsRecording(false)
    setMicLevel(0)
  }, [])

  useEffect(() => {
    turnStateRef.current = turnState
  }, [turnState])

  if (!playerRef.current && typeof window !== 'undefined') {
    playerRef.current = new PcmStreamPlayer((playing) => {
      if (mountedRef.current) {
        setIsAudioPlaying(playing)
      }
    })
  }

  const notifyStreamingListeners = useCallback((payload: StreamingPayload | null) => {
    streamingContentRef.current = payload
    for (const listener of streamingListenersRef.current) {
      listener(payload)
    }
  }, [])

  const cancelPendingRafFlush = useCallback(() => {
    if (rafFlushRef.current !== null && typeof window !== 'undefined') {
      window.cancelAnimationFrame(rafFlushRef.current)
      rafFlushRef.current = null
    }
  }, [])

  const scheduleStreamingFlush = useCallback(
    (messageId: string, content: string) => {
      streamingContentRef.current = { messageId, content }
      if (typeof window === 'undefined' || typeof window.requestAnimationFrame !== 'function') {
        notifyStreamingListeners({ messageId, content })
        return
      }
      if (rafFlushRef.current !== null) return
      rafFlushRef.current = window.requestAnimationFrame(() => {
        rafFlushRef.current = null
        notifyStreamingListeners(streamingContentRef.current)
      })
    },
    [notifyStreamingListeners],
  )

  const subscribeStreamingContent = useCallback(
    (listener: (payload: StreamingPayload | null) => void) => {
      streamingListenersRef.current.add(listener)
      return () => {
        streamingListenersRef.current.delete(listener)
      }
    },
    [],
  )

  const getStreamingContent = useCallback(
    (messageId: string): string | null => {
      const curr = streamingContentRef.current
      return curr && curr.messageId === messageId ? curr.content : null
    },
    [],
  )

  const syncAssistantMessage = useCallback(
    (
      next: ReturnType<typeof turnRuntimeReducer>,
      streaming: boolean,
      options?: { error?: string; stopped?: boolean },
    ) => {
      if (!next.activeConversationId || !next.activeAssistantMessageId) return
      callbacksRef.current.onUpdateMessage(
        next.activeConversationId,
        next.activeAssistantMessageId,
        (msg) => ({
          ...msg,
          content: next.assistantBuffer || msg.content,
          isStreaming: streaming,
          stopped: options?.stopped ?? msg.stopped,
          error: options?.error ?? msg.error,
          rtsiSteps: next.rtsiSteps,
          spokenPhrases: next.spokenPhrases,
          awaitUser: next.awaitUser ?? msg.awaitUser,
        }),
      )
    },
    [],
  )

  const resetActiveTurnInFinally = useCallback(
    (errorMessage?: string) => {
      const prev = turnStateRef.current
      if (prev.phase === 'idle') return
      const next = turnRuntimeReducer(prev, { type: 'turn_reset' })
      turnStateRef.current = next
      dispatch({ type: 'turn_reset' })
      syncAssistantMessage(next, false, errorMessage ? { error: errorMessage } : undefined)
      voiceTurnTargetRef.current = null
    },
    [syncAssistantMessage],
  )

  const handleParsedEvent = useCallback(
    (evt: IncomingBasketEvent) => {
      const prev = turnStateRef.current

      if (evt.type === 'llm.token') {
        const next = turnRuntimeReducer(prev, { type: 'ws_event', event: evt })
        turnStateRef.current = next
        if (next.activeAssistantMessageId) {
          scheduleStreamingFlush(next.activeAssistantMessageId, next.assistantBuffer)
        }
        return
      }

      if (evt.type === 'rtsi.bridge_status') {
        const dataObj =
          typeof evt.data === 'object' && evt.data !== null
            ? (evt.data as Record<string, unknown>)
            : null
        if (dataObj && 'connected' in dataObj) {
          setBridgeConnected(Boolean(dataObj.connected))
        }
        return
      }

      if (evt.type === 'quince.state_updated' && evt.data && typeof evt.data === 'object') {
        const d = evt.data as { cloud?: boolean; active_chat_id?: string | null }
        callbacksRef.current.onRemoteStateUpdated?.(d)
        return
      }

      if (evt.type === 'quince.conversation_updated' && evt.data && typeof evt.data === 'object') {
        const d = evt.data as {
          conversation?: Conversation
          active_chat_id?: string | null
          source?: string
        }
        const nativeTarget = remoteNativeTurnRef.current
        if (nativeTarget) {
          cancelPendingRafFlush()
          notifyStreamingListeners(null)
          callbacksRef.current.onRevertRemoteTurnPlaceholders?.(nativeTarget.conversationId, [
            nativeTarget.userMessageId,
            nativeTarget.assistantMessageId,
          ])
          remoteNativeTurnRef.current = null
        }
        if (d.conversation) {
          callbacksRef.current.onRemoteConversationUpdated?.({
            conversation: d.conversation,
            active_chat_id: d.active_chat_id,
            source: d.source,
          })
        }
        return
      }

      if (evt.type === 'quince.conversation_deleted' && evt.data && typeof evt.data === 'object') {
        const d = evt.data as { chat_id?: string; active_chat_id?: string | null }
        if (d.chat_id) {
          callbacksRef.current.onRemoteConversationDeleted?.({
            chat_id: d.chat_id,
            active_chat_id: d.active_chat_id,
          })
        }
        return
      }

      if (evt.type === 'quince.turn_activity' && evt.data && typeof evt.data === 'object') {
        const d = evt.data as {
          phase?: string
          chat_id?: string | null
          user_text?: string
          delta?: string
          status?: string
          stopped?: boolean
          error?: string
        }
        const phase = (d.phase || 'idle') as TurnPhase
        // Ignore remote notifications if this tab is actively driving its own local turn
        if (voiceTurnTargetRef.current || (prev.phase !== 'idle' && !remoteNativeTurnRef.current)) {
          return
        }

        if (phase === 'idle') {
          const nativeTarget = remoteNativeTurnRef.current
          cancelPendingRafFlush()
          notifyStreamingListeners(null)
          if (nativeTarget) {
            remoteNativeTurnRef.current = null
            if (d.stopped && prev.assistantBuffer.trim()) {
              syncAssistantMessage(prev, false, { stopped: true })
            } else {
              callbacksRef.current.onRevertRemoteTurnPlaceholders?.(nativeTarget.conversationId, [
                nativeTarget.userMessageId,
                nativeTarget.assistantMessageId,
              ])
            }
          }
          if (d.error) {
            callbacksRef.current.onNotifyError?.(d.error)
          }
          const idleAction = {
            type: 'remote_activity' as const,
            phase: 'idle' as const,
            error: d.error,
          }
          turnStateRef.current = turnRuntimeReducer(turnStateRef.current, idleAction)
          dispatch(idleAction)
          return
        }

        let target = remoteNativeTurnRef.current
        if (!target) {
          const created = callbacksRef.current.onEnsureRemoteTurnTarget?.(d.chat_id ?? null)
          if (!created) return
          target = {
            conversationId: created.conversationId,
            userMessageId: created.userMessageId,
            assistantMessageId: created.assistantMessageId,
            gotTranscript: false,
          }
          remoteNativeTurnRef.current = target
        }

        if (d.user_text && d.user_text.trim() && !target.gotTranscript) {
          target.gotTranscript = true
          const transcript = d.user_text.trim()
          callbacksRef.current.onUpdateMessage(
            target.conversationId,
            target.userMessageId,
            (m) => ({
              ...m,
              content: transcript,
            }),
          )
        }

        const action = {
          type: 'remote_activity' as const,
          phase,
          conversationId: target.conversationId,
          assistantMessageId: target.assistantMessageId,
          userText: d.user_text,
          delta: d.delta,
          status: d.status,
        }
        const next = turnRuntimeReducer(turnStateRef.current, action)
        turnStateRef.current = next

        if (d.delta) {
          scheduleStreamingFlush(target.assistantMessageId, next.assistantBuffer)
        }
        if (
          !d.delta ||
          prev.phase !== next.phase ||
          prev.rtsiActive !== next.rtsiActive
        ) {
          dispatch(action)
        }
        if (phase === 'rtsi' || phase === 'speaking') {
          syncAssistantMessage(next, true)
        }
        return
      }

      if (evt.type === 'tts.error') {
        const msg =
          typeof evt.data === 'object' && evt.data && 'message' in evt.data
            ? String((evt.data as { message?: unknown }).message)
            : 'TTS unavailable'
        callbacksRef.current.onNotifyError?.(msg)
        return
      }

      if (evt.type === 'integration.auth_required' && evt.data && typeof evt.data === 'object') {
        const d = evt.data as Record<string, unknown>
        callbacksRef.current.onIntegrationAuthRequired?.({
          provider: String(d.provider || 'google_workspace'),
          service: String(d.service || ''),
          error: String(d.error || ''),
          message: String(d.message || 'Google Workspace authorization required.'),
          missing_scopes: Array.isArray(d.missing_scopes)
            ? d.missing_scopes.map((s) => String(s))
            : [],
        })
        return
      }

      const next = turnRuntimeReducer(prev, { type: 'ws_event', event: evt })
      turnStateRef.current = next
      dispatch({ type: 'ws_event', event: evt })

      if (evt.type === 'started' && next.turnMode === 'voice') {
        wsStreamReadyRef.current = true
        const activeWs = wsRef.current
        if (activeWs && activeWs.readyState === WebSocket.OPEN) {
          const queued = pendingAudioChunksRef.current
          pendingAudioChunksRef.current = []
          for (const chunk of queued) {
            activeWs.send(chunk)
          }
          if (pendingStopVoiceRef.current) {
            pendingStopVoiceRef.current = false
            activeWs.send(JSON.stringify({ type: 'stop' }))
            const transcribingAction = { type: 'ws_event' as const, event: { type: 'stt.started' } }
            const nextTranscribing = turnRuntimeReducer(turnStateRef.current, transcribingAction)
            turnStateRef.current = nextTranscribing
            dispatch(transcribingAction)
          }
        } else {
          pendingAudioChunksRef.current = []
          pendingStopVoiceRef.current = false
        }
      }

      if (evt.type === 'stt.final' && typeof evt.data === 'string' && evt.data.trim()) {
        const target = voiceTurnTargetRef.current
        if (target && !target.awaitingReply && target.userMessageId) {
          target.gotTranscript = true
          const transcript = evt.data.trim()
          callbacksRef.current.onUpdateMessage(
            target.conversationId,
            target.userMessageId,
            (m) => ({
              ...m,
              content: transcript,
            }),
          )
        }
      }

      if (
        evt.type === 'rtsi.session' ||
        evt.type === 'rtsi.status' ||
        evt.type === 'rtsi.speak' ||
        evt.type === 'rtsi.await_user' ||
        evt.type === 'rtsi.ended'
      ) {
        syncAssistantMessage(next, true)
      } else if (evt.type === 'llm.final') {
        cancelPendingRafFlush()
        notifyStreamingListeners(null)
        syncAssistantMessage(next, true)
      } else if (evt.type === 'pipeline.completed' || evt.type === 'final') {
        cancelPendingRafFlush()
        notifyStreamingListeners(null)
        cleanupVoiceCapture(false)
        const target = voiceTurnTargetRef.current
        if (target && !target.awaitingReply && target.userMessageId && !target.gotTranscript) {
          callbacksRef.current.onUpdateMessage(
            target.conversationId,
            target.userMessageId,
            (m) => ({
              ...m,
              content: m.content === 'Listening...' ? 'No speech detected' : m.content,
            }),
          )
          syncAssistantMessage(next, false, {
            error: 'No speech detected — please try again.',
          })
        } else {
          syncAssistantMessage(next, false)
        }
        voiceTurnTargetRef.current = null
      } else if (evt.type === 'cancelled') {
        cancelPendingRafFlush()
        notifyStreamingListeners(null)
        cleanupVoiceCapture(true)
        syncAssistantMessage(next, false, { stopped: true })
        voiceTurnTargetRef.current = null
      } else if (evt.type === 'error') {
        cancelPendingRafFlush()
        notifyStreamingListeners(null)
        cleanupVoiceCapture(true)
        const errMsg = next.lastError?.message || 'Something went wrong'
        const target = voiceTurnTargetRef.current
        if (target && !target.awaitingReply && target.userMessageId && !target.gotTranscript) {
          callbacksRef.current.onUpdateMessage(
            target.conversationId,
            target.userMessageId,
            (m) => ({
              ...m,
              content: m.content === 'Listening...' ? 'Voice capture failed' : m.content,
            }),
          )
        }
        syncAssistantMessage(next, false, { error: errMsg })
        voiceTurnTargetRef.current = null
        callbacksRef.current.onNotifyError?.(errMsg)
      }
    },
    [cancelPendingRafFlush, cleanupVoiceCapture, notifyStreamingListeners, scheduleStreamingFlush, syncAssistantMessage],
  )

  const flushConnectingWaiters = useCallback((connected: boolean) => {
    const waiters = connectingWaitersRef.current
    if (waiters.length === 0) return
    connectingWaitersRef.current = []
    for (const resolve of waiters) {
      resolve(connected)
    }
  }, [])

  const connect = useCallback(() => {
    if (!mountedRef.current) return
    if (reconnectTimerRef.current) {
      window.clearTimeout(reconnectTimerRef.current)
      reconnectTimerRef.current = null
    }
    if (
      wsRef.current &&
      (wsRef.current.readyState === WebSocket.OPEN ||
        wsRef.current.readyState === WebSocket.CONNECTING)
    ) {
      return
    }

    setConnectionState((prev) =>
      prev === 'disconnected' && reconnectAttemptRef.current >= 5
        ? 'disconnected'
        : reconnectAttemptRef.current > 0
          ? 'reconnecting'
          : 'connecting',
    )

    try {
      const ws = new WebSocket(BASKET_WS_URL)
      ws.binaryType = 'arraybuffer'
      wsRef.current = ws

      ws.onopen = () => {
        if (!mountedRef.current || wsRef.current !== ws) return
        lastActivityRef.current = Date.now()
        reconnectAttemptRef.current = 0
        setConnectionState('connected')
        flushConnectingWaiters(true)
        if (pingTimerRef.current) window.clearInterval(pingTimerRef.current)
        pingTimerRef.current = window.setInterval(() => {
          if (wsRef.current !== ws || ws.readyState !== WebSocket.OPEN) return
          if (Date.now() - lastActivityRef.current > 50000) {
            try {
              ws.close(4000, 'Heartbeat timeout')
            } catch {
              // ignore close failure
            }
            return
          }
          ws.send(JSON.stringify({ type: 'ping' }))
        }, 20000)
      }

      ws.onmessage = async (event: MessageEvent) => {
        if (!mountedRef.current || wsRef.current !== ws) return
        lastActivityRef.current = Date.now()
        if (event.data instanceof ArrayBuffer) {
          if (acceptAudioRef.current) {
            playerRef.current?.enqueuePcm16(event.data)
          }
          return
        }
        if (typeof Blob !== 'undefined' && event.data instanceof Blob) {
          const buf = await event.data.arrayBuffer()
          if (!mountedRef.current || wsRef.current !== ws) return
          if (acceptAudioRef.current) {
            playerRef.current?.enqueuePcm16(buf)
          }
          return
        }
        if (typeof event.data === 'string') {
          try {
            const parsed = JSON.parse(event.data) as IncomingBasketEvent
            handleParsedEvent(parsed)
          } catch {
            // ignore non-JSON frame
          }
        }
      }

      ws.onerror = () => {
        if (!mountedRef.current || wsRef.current !== ws) return
        // onclose handles backoff state transitions
      }

      ws.onclose = () => {
        if (!mountedRef.current || wsRef.current !== ws) return
        flushConnectingWaiters(false)
        if (pingTimerRef.current) {
          window.clearInterval(pingTimerRef.current)
          pingTimerRef.current = null
        }
        wsRef.current = null
        if (turnStateRef.current.phase !== 'idle') {
          cancelPendingRafFlush()
          notifyStreamingListeners(null)
          cleanupVoiceCapture(true)
          const next = turnRuntimeReducer(turnStateRef.current, { type: 'ws_disconnected' })
          turnStateRef.current = next
          dispatch({ type: 'ws_disconnected' })
          syncAssistantMessage(next, false, { error: 'Connection lost' })
          voiceTurnTargetRef.current = null
          remoteNativeTurnRef.current = null
        } else {
          cleanupVoiceCapture(true)
        }
        const attempt = reconnectAttemptRef.current + 1
        reconnectAttemptRef.current = attempt
        setConnectionState(attempt <= 4 ? 'reconnecting' : 'disconnected')
        const delayMs = Math.min(8000, 500 * Math.pow(1.6, Math.min(attempt - 1, 5)))
        reconnectTimerRef.current = window.setTimeout(() => {
          connectRef.current()
        }, delayMs)
      }
    } catch {
      flushConnectingWaiters(false)
      setConnectionState('disconnected')
    }
  }, [cancelPendingRafFlush, cleanupVoiceCapture, flushConnectingWaiters, handleParsedEvent, notifyStreamingListeners, syncAssistantMessage])

  connectRef.current = connect

  const waitForSocketOpen = useCallback((timeoutMs = 1500): Promise<boolean> => {
    const existing = wsRef.current
    if (existing && existing.readyState === WebSocket.OPEN) {
      return Promise.resolve(true)
    }
    if (!existing || existing.readyState === WebSocket.CLOSED || existing.readyState === WebSocket.CLOSING) {
      connectRef.current()
    }
    return new Promise((resolve) => {
      let settled = false
      const done = (ok: boolean) => {
        if (settled) return
        settled = true
        window.clearTimeout(timer)
        resolve(ok)
      }
      const timer = window.setTimeout(() => {
        connectingWaitersRef.current = connectingWaitersRef.current.filter((cb) => cb !== done)
        done(wsRef.current?.readyState === WebSocket.OPEN)
      }, timeoutMs)
      connectingWaitersRef.current.push(done)
    })
  }, [])

  useEffect(() => {
    mountedRef.current = true
    connectRef.current()

    const onOnlineOrVisible = () => {
      if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return
      const cur = wsRef.current
      if (!cur || cur.readyState === WebSocket.CLOSED || cur.readyState === WebSocket.CLOSING) {
        reconnectAttemptRef.current = 0
        connectRef.current()
      }
    }
    if (typeof window !== 'undefined') {
      window.addEventListener('online', onOnlineOrVisible)
      document.addEventListener('visibilitychange', onOnlineOrVisible)
    }

    return () => {
      mountedRef.current = false
      flushConnectingWaiters(false)
      if (typeof window !== 'undefined') {
        window.removeEventListener('online', onOnlineOrVisible)
        document.removeEventListener('visibilitychange', onOnlineOrVisible)
      }
      if (reconnectTimerRef.current) {
        window.clearTimeout(reconnectTimerRef.current)
        reconnectTimerRef.current = null
      }
      if (pingTimerRef.current) {
        window.clearInterval(pingTimerRef.current)
        pingTimerRef.current = null
      }
      micRef.current?.stop()
      sseAbortRef.current?.abort()
      const activeWs = wsRef.current
      wsRef.current = null
      activeWs?.close()
      playerRef.current?.dispose()
    }
  }, [flushConnectingWaiters])

  const sendText = useCallback(
    async (
      text: string,
      conversationId: string,
      history: ChatMessage[],
      settings: BasketSettings,
    ) => {
      const trimmed = text.trim()
      if (!trimmed) return

      if (turnStateRef.current.phase === 'awaiting_user') {
        const ws = wsRef.current
        const next = turnRuntimeReducer(turnStateRef.current, {
          type: 'mark_await_user_answered',
          answer: trimmed,
        })
        turnStateRef.current = next
        dispatch({ type: 'mark_await_user_answered', answer: trimmed })
        syncAssistantMessage(next, true)
        if (ws && ws.readyState === WebSocket.OPEN) {
          ws.send(JSON.stringify({ type: 'await_user_response', answer: trimmed }))
        } else {
          resetActiveTurnInFinally('Connection lost')
          callbacksRef.current.onNotifyError?.('Connection lost')
        }
        return
      }

      if (turnStateRef.current.phase !== 'idle') {
        cancelPendingRafFlush()
        notifyStreamingListeners(null)
        sseAbortRef.current?.abort()
        sseAbortRef.current = null
        const prev = turnStateRef.current
        const cancelledPrev = turnRuntimeReducer(prev, { type: 'local_cancel' })
        turnStateRef.current = cancelledPrev
        syncAssistantMessage(cancelledPrev, false, { stopped: true })
        if (wsRef.current && wsRef.current.readyState === WebSocket.OPEN) {
          wsRef.current.send(JSON.stringify({ type: 'cancel' }))
        }
      }
      acceptAudioRef.current = true
      playerRef.current?.stopAll()

      const userMsg: ChatMessage = {
        id: createId('msg'),
        role: 'user',
        content: trimmed,
        createdAt: Date.now(),
      }
      const assistantId = createId('msg')
      const assistantPlaceholder: ChatMessage = {
        id: assistantId,
        role: 'assistant',
        content: '',
        createdAt: Date.now(),
        isStreaming: true,
        rtsiSteps: [],
        spokenPhrases: [],
        metadata: { model: settings.model || undefined },
      }

      callbacksRef.current.onAppendMessage(conversationId, userMsg)
      callbacksRef.current.onAppendMessage(conversationId, assistantPlaceholder)

      const beginAction = {
        type: 'begin_turn' as const,
        conversationId,
        assistantMessageId: assistantId,
        mode: 'text' as const,
      }
      turnStateRef.current = turnRuntimeReducer(turnStateRef.current, beginAction)
      dispatch(beginAction)

      const llmMessages = history
        .filter((m) => !m.error && m.content.trim().length > 0)
        .slice(-16)
        .map((m) => ({
          role: m.role,
          content: m.content,
        }))

      const requestPayload = {
        type: 'text_input',
        application: 'quince',
        mode: settings.rtsiEnabled ? 'rtsi' : 'auto',
        cloud: Boolean(settings.cloud),
        text: trimmed,
        synthesize_speech: settings.synthesizeSpeech,
        chat_id: conversationId,
        retrieve_chat: settings.retrieveChat,
        retrieve_notes: settings.retrieveNotes,
        llm: {
          model: settings.model || undefined,
          messages: llmMessages,
          temperature: settings.temperature,
          max_tokens: settings.maxTokens,
          abstracted: true,
        },
        tts: {
          voice: settings.voice || undefined,
        },
      }

      let ws = wsRef.current
      if (!ws || ws.readyState !== WebSocket.OPEN) {
        if (ws?.readyState === WebSocket.CONNECTING) {
          await waitForSocketOpen(1200)
          ws = wsRef.current
        }
      }
      if (ws && ws.readyState === WebSocket.OPEN) {
        ws.send(JSON.stringify(requestPayload))
        return
      }

      // Fallback to Basket HTTP SSE /chat/text if WebSocket isn't open
      const abort = new AbortController()
      sseAbortRef.current = abort
      try {
        await streamTextChatSse(
          requestPayload,
          {
            onDelta: (token) => handleParsedEvent({ type: 'llm.token', data: token }),
            onFinal: (finalText) => handleParsedEvent({ type: 'llm.final', data: finalText }),
            onDone: () => handleParsedEvent({ type: 'pipeline.completed' }),
            onError: (message) =>
              handleParsedEvent({ type: 'error', data: { code: 'sse_error', message } }),
          },
          abort.signal,
        )
      } catch (err) {
        if ((err as Error)?.name === 'AbortError') {
          handleParsedEvent({ type: 'cancelled' })
          return
        }
        const msg =
          err instanceof Error
            ? `Basket unreachable (${msgOrFallback(err.message)}).`
            : 'Basket server is currently unreachable.'
        handleParsedEvent({ type: 'error', data: { code: 'offline', message: msg } })
      } finally {
        if (sseAbortRef.current === abort) {
          sseAbortRef.current = null
        }
        resetActiveTurnInFinally()
      }
    },
    [handleParsedEvent, resetActiveTurnInFinally, waitForSocketOpen],
  )

  const sendAwaitUserAnswer = useCallback((answer: string) => {
    const trimmed = answer.trim()
    if (!trimmed) return
    const current = turnStateRef.current
    dispatch({ type: 'mark_await_user_answered', answer: trimmed })
    if (current.activeConversationId && current.activeAssistantMessageId) {
      callbacksRef.current.onUpdateMessage(
        current.activeConversationId,
        current.activeAssistantMessageId,
        (m) => ({
          ...m,
          awaitUser: m.awaitUser
            ? { ...m.awaitUser, status: 'answered', answer: trimmed }
            : undefined,
        }),
      )
    }
    const ws = wsRef.current
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(
        JSON.stringify({
          type: 'await_user_response',
          answer: trimmed,
          action_id: current.awaitUser?.action_id,
          approval_token: current.awaitUser?.approval_token,
        }),
      )
    } else {
      callbacksRef.current.onNotifyError?.('WebSocket disconnected before sending approval.')
    }
  }, [])

  const startVoice = useCallback(
    async (
      conversationId: string,
      history: ChatMessage[],
      settings: BasketSettings,
    ) => {
      let ws = wsRef.current
      if (!ws || ws.readyState !== WebSocket.OPEN) {
        await waitForSocketOpen(1500)
        ws = wsRef.current
      }
      if (!ws || ws.readyState !== WebSocket.OPEN) {
        callbacksRef.current.onNotifyError?.(
          'Basket WebSocket is still connecting — retrying shortly.',
        )
        return
      }

      const awaitingUser = turnStateRef.current.phase === 'awaiting_user'
      if (turnStateRef.current.phase !== 'idle' && !awaitingUser) {
        cancelPendingRafFlush()
        notifyStreamingListeners(null)
        sseAbortRef.current?.abort()
        sseAbortRef.current = null
        const prev = turnStateRef.current
        const cancelledPrev = turnRuntimeReducer(prev, { type: 'local_cancel' })
        turnStateRef.current = cancelledPrev
        syncAssistantMessage(cancelledPrev, false, { stopped: true })
        ws.send(JSON.stringify({ type: 'cancel' }))
      }
      acceptAudioRef.current = true
      playerRef.current?.stopAll()

      let userMessageId: string | null = null
      let assistantMessageId = turnStateRef.current.activeAssistantMessageId || createId('msg')

      if (!awaitingUser) {
        userMessageId = createId('msg')
        assistantMessageId = createId('msg')
        callbacksRef.current.onAppendMessage(conversationId, {
          id: userMessageId,
          role: 'user',
          content: 'Listening...',
          createdAt: Date.now(),
          metadata: { fromVoice: true },
        })
        callbacksRef.current.onAppendMessage(conversationId, {
          id: assistantMessageId,
          role: 'assistant',
          content: '',
          createdAt: Date.now(),
          isStreaming: true,
          rtsiSteps: [],
          spokenPhrases: [],
          metadata: { model: settings.model || undefined },
        })

        const beginAction = {
          type: 'begin_turn' as const,
          conversationId,
          assistantMessageId,
          mode: 'voice' as const,
        }
        turnStateRef.current = turnRuntimeReducer(turnStateRef.current, beginAction)
        dispatch(beginAction)
      }

      voiceAttemptIdRef.current += 1
      const attemptId = voiceAttemptIdRef.current
      wsStreamReadyRef.current = false
      pendingStopVoiceRef.current = false
      pendingAudioChunksRef.current = []

      voiceTurnTargetRef.current = {
        conversationId,
        userMessageId,
        assistantMessageId,
        awaitingReply: awaitingUser,
        gotTranscript: false,
      }

      try {
        ws.send(
          JSON.stringify({
            type: 'start',
            application: 'quince',
            prompt:
              "You are Quince, an intelligent, private, local-first personal AI assistant on Windows powered by Basket. The user speaks to you directly about daily tasks, reminders, notes, desktop applications, Google Workspace, web research, and browser automation. Accurately transcribe the user's English speech verbatim, recognizing 'Quince' whenever addressed. Return only the exact words spoken without translating, summarizing, or inventing words.",
            mode: settings.rtsiEnabled ? 'rtsi' : 'auto',
            cloud: Boolean(settings.cloud),
            synthesize_speech: settings.synthesizeSpeech,
            stream: true,
            sample_rate: 16000,
            chat_id: conversationId,
            retrieve_chat: settings.retrieveChat,
            retrieve_notes: settings.retrieveNotes,
            llm: {
              model: settings.model || undefined,
              messages: history
                .filter((m) => !m.error && m.content.trim().length > 0)
                .slice(-16)
                .map((m) => ({
                  role: m.role,
                  content: m.content,
                })),
              temperature: settings.temperature,
              max_tokens: settings.maxTokens,
              abstracted: true,
            },
            tts: {
              voice: settings.voice || undefined,
            },
          }),
        )

        const controller = await startMicCapture(
          (chunk) => {
            if (voiceAttemptIdRef.current !== attemptId || ws.readyState !== WebSocket.OPEN) {
              return
            }
            if (wsStreamReadyRef.current) {
              ws.send(chunk)
            } else if (pendingAudioChunksRef.current.length < 60) {
              pendingAudioChunksRef.current.push(chunk)
            }
          },
          (level) => {
            if (voiceAttemptIdRef.current === attemptId) {
              setMicLevel(level)
            }
          },
        )
        if (!mountedRef.current || voiceAttemptIdRef.current !== attemptId || ws.readyState !== WebSocket.OPEN) {
          controller.stop()
          return
        }
        micRef.current = controller
        setIsRecording(true)
      } catch (err) {
        cleanupVoiceCapture(true)
        const errMsg = err instanceof Error ? err.message : 'Unable to access microphone.'
        resetActiveTurnInFinally(errMsg)
        callbacksRef.current.onNotifyError?.(errMsg)
      }
    },
    [cleanupVoiceCapture, resetActiveTurnInFinally, waitForSocketOpen],
  )

  const stopVoice = useCallback(() => {
    voiceAttemptIdRef.current += 1
    micRef.current?.stop()
    micRef.current = null
    setIsRecording(false)
    setMicLevel(0)
    const ws = wsRef.current
    if (!ws || ws.readyState !== WebSocket.OPEN) {
      wsStreamReadyRef.current = false
      pendingStopVoiceRef.current = false
      pendingAudioChunksRef.current = []
      return
    }
    if (wsStreamReadyRef.current) {
      const queued = pendingAudioChunksRef.current
      pendingAudioChunksRef.current = []
      for (const chunk of queued) {
        ws.send(chunk)
      }
      ws.send(JSON.stringify({ type: 'stop' }))
      const next = turnRuntimeReducer(turnStateRef.current, {
        type: 'ws_event',
        event: { type: 'stt.started' },
      })
      turnStateRef.current = next
      dispatch({ type: 'ws_event', event: { type: 'stt.started' } })
    } else {
      pendingStopVoiceRef.current = true
    }
  }, [])

  const cancelTurn = useCallback(() => {
    acceptAudioRef.current = false
    cancelPendingRafFlush()
    notifyStreamingListeners(null)
    cleanupVoiceCapture(true)
    playerRef.current?.stopAll()
    sseAbortRef.current?.abort()
    sseAbortRef.current = null

    const ws = wsRef.current
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify({ type: 'cancel' }))
    }

    const prev = turnStateRef.current
    const next = turnRuntimeReducer(prev, { type: 'local_cancel' })
    turnStateRef.current = next
    dispatch({ type: 'local_cancel' })
    syncAssistantMessage(next, false, { stopped: true })
    voiceTurnTargetRef.current = null
  }, [cancelPendingRafFlush, cleanupVoiceCapture, notifyStreamingListeners, syncAssistantMessage])

  const stopAudioPlayback = useCallback(() => {
    acceptAudioRef.current = false
    playerRef.current?.stopAll()
  }, [])

  const reconnectNow = useCallback(() => {
    reconnectAttemptRef.current = 0
    if (reconnectTimerRef.current) {
      window.clearTimeout(reconnectTimerRef.current)
      reconnectTimerRef.current = null
    }
    const existing = wsRef.current
    if (existing && existing.readyState !== WebSocket.OPEN) {
      wsRef.current = null
      try {
        existing.close()
      } catch {
        // ignore close failure
      }
    }
    connect()
  }, [connect])

  const sendSharedState = useCallback(
    (patch: { cloud?: boolean; active_chat_id?: string | null }) => {
      const ws = wsRef.current
      if (ws && ws.readyState === WebSocket.OPEN) {
        ws.send(JSON.stringify({ type: 'quince.set_state', ...patch }))
      }
    },
    [],
  )

  return {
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
  }
}

function msgOrFallback(msg: string): string {
  return msg || 'network error'
}
