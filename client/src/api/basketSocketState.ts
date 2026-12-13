import { AwaitUserPrompt, ConfirmationPreview, RtsiStep, TurnPhase } from '../types/chat'
import { createId } from '../lib/utils'

export interface IncomingBasketEvent {
  application?: string
  type: string
  mode?: string
  code?: string
  message?: string
  data?: unknown
}

export interface TurnRuntimeState {
  phase: TurnPhase
  turnMode: 'text' | 'voice' | null
  rtsiActive: boolean
  activeConversationId: string | null
  activeAssistantMessageId: string | null
  transcriptPreview: string
  assistantBuffer: string
  rtsiSteps: RtsiStep[]
  spokenPhrases: string[]
  awaitUser: AwaitUserPrompt | null
  lastError: { code: string; message: string } | null
}

export const INITIAL_TURN_STATE: TurnRuntimeState = {
  phase: 'idle',
  turnMode: null,
  rtsiActive: false,
  activeConversationId: null,
  activeAssistantMessageId: null,
  transcriptPreview: '',
  assistantBuffer: '',
  rtsiSteps: [],
  spokenPhrases: [],
  awaitUser: null,
  lastError: null,
}

export type TurnAction =
  | {
      type: 'begin_turn'
      conversationId: string
      assistantMessageId: string
      mode: 'text' | 'voice'
    }
  | {
      type: 'mark_await_user_answered'
      answer: string
    }
  | {
      type: 'ws_event'
      event: IncomingBasketEvent
    }
  | {
      type: 'local_cancel'
    }
  | {
      type: 'ws_disconnected'
    }
  | {
      type: 'turn_reset'
    }
  | {
      type: 'remote_activity'
      phase: TurnPhase
      conversationId?: string | null
      assistantMessageId?: string | null
      userText?: string
      delta?: string
      status?: string
      error?: string
    }

function completeRunningSteps(steps: RtsiStep[]): RtsiStep[] {
  return steps.map((step) =>
    step.status === 'running' || step.status === 'waiting'
      ? { ...step, status: 'completed' }
      : step,
  )
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null
}

export function turnRuntimeReducer(
  state: TurnRuntimeState,
  action: TurnAction,
): TurnRuntimeState {
  switch (action.type) {
    case 'begin_turn':
      return {
        phase: action.mode === 'voice' ? 'listening' : 'thinking',
        turnMode: action.mode,
        rtsiActive: false,
        activeConversationId: action.conversationId,
        activeAssistantMessageId: action.assistantMessageId,
        transcriptPreview: '',
        assistantBuffer: '',
        rtsiSteps: [],
        spokenPhrases: [],
        awaitUser: null,
        lastError: null,
      }

    case 'mark_await_user_answered':
      return {
        ...state,
        phase: state.rtsiActive ? 'rtsi' : 'thinking',
        awaitUser: state.awaitUser
          ? { ...state.awaitUser, status: 'answered', answer: action.answer }
          : null,
        rtsiSteps: state.rtsiSteps.map((step) =>
          step.status === 'waiting'
            ? { ...step, status: 'completed', detail: `${step.detail || ''} → ${action.answer}`.trim() }
            : step,
        ),
      }

    case 'local_cancel':
    case 'ws_disconnected':
    case 'turn_reset':
      return {
        ...state,
        phase: 'idle',
        rtsiActive: false,
        transcriptPreview: '',
        awaitUser: null,
        rtsiSteps:
          action.type === 'ws_disconnected'
            ? state.rtsiSteps.map((s) =>
                s.status === 'running' || s.status === 'waiting'
                  ? { ...s, status: 'error' }
                  : s,
              )
            : completeRunningSteps(state.rtsiSteps),
      }

    case 'remote_activity': {
      if (action.phase === 'listening') {
        return {
          phase: 'listening',
          turnMode: 'voice',
          rtsiActive: false,
          activeConversationId: action.conversationId ?? state.activeConversationId,
          activeAssistantMessageId: action.assistantMessageId ?? state.activeAssistantMessageId,
          transcriptPreview: '',
          assistantBuffer: '',
          rtsiSteps: [],
          spokenPhrases: [],
          awaitUser: null,
          lastError: null,
        }
      }

      if (action.phase === 'idle') {
        return {
          ...state,
          phase: 'idle',
          rtsiActive: false,
          transcriptPreview: '',
          awaitUser: null,
          rtsiSteps: completeRunningSteps(state.rtsiSteps),
          lastError: action.error
            ? { code: 'remote_turn_failed', message: action.error }
            : state.lastError,
        }
      }

      let nextSteps = state.rtsiSteps
      if (action.phase === 'rtsi') {
        const status = (action.status || '').trim()
        nextSteps = [...state.rtsiSteps]
        if (nextSteps.length === 0) {
          nextSteps.push({
            id: createId('step'),
            timestamp: Date.now(),
            kind: 'session',
            label: 'Browser agent engaged',
            detail: status || 'Inspecting page state & tools',
            status: 'running',
          })
        } else if (status) {
          const lastIdx = nextSteps.length - 1
          if (nextSteps[lastIdx].status === 'running') {
            nextSteps[lastIdx] = { ...nextSteps[lastIdx], detail: status }
          } else {
            nextSteps.push({
              id: createId('step'),
              timestamp: Date.now(),
              kind: 'tool',
              label: 'RTSI',
              detail: status,
              status: 'running',
            })
          }
        }
      } else if (action.phase === 'speaking') {
        nextSteps = completeRunningSteps(state.rtsiSteps)
      }

      return {
        ...state,
        phase: action.phase,
        turnMode: 'voice',
        rtsiActive: action.phase === 'rtsi' || action.phase === 'awaiting_user',
        activeConversationId: action.conversationId ?? state.activeConversationId,
        activeAssistantMessageId: action.assistantMessageId ?? state.activeAssistantMessageId,
        transcriptPreview:
          action.userText !== undefined ? action.userText : state.transcriptPreview,
        assistantBuffer: action.delta
          ? state.assistantBuffer + action.delta
          : state.assistantBuffer,
        rtsiSteps: nextSteps,
      }
    }

    case 'ws_event': {
      const { type, data } = action.event
      const payload = asRecord(data)

      switch (type) {
        case 'ready':
        case 'pong':
          return state

        case 'started':
        case 'pipeline.started': {
          const mode =
            typeof payload?.mode === 'string'
              ? payload.mode
              : typeof action.event.mode === 'string'
                ? action.event.mode
                : undefined
          if (state.phase === 'awaiting_user') return state
          const nextPhase: TurnPhase =
            mode === 'voice_to_voice'
              ? 'listening'
              : mode === 'text'
                ? 'thinking'
                : state.turnMode === 'voice' && state.phase === 'listening'
                  ? 'listening'
                  : 'thinking'
          return {
            ...state,
            phase: nextPhase,
            lastError: null,
          }
        }

        case 'final':
          return state.phase === 'idle'
            ? state
            : {
                ...state,
                phase: 'idle',
                rtsiActive: false,
                transcriptPreview: '',
                rtsiSteps: completeRunningSteps(state.rtsiSteps),
              }

        case 'stt.started':
          return {
            ...state,
            phase: 'transcribing',
          }

        case 'stt.partial':
          return {
            ...state,
            phase: 'transcribing',
            transcriptPreview:
              state.turnMode === 'voice'
                ? typeof data === 'string'
                  ? data
                  : String(payload?.text ?? '')
                : state.transcriptPreview,
          }

        case 'stt.final':
          return {
            ...state,
            phase: state.rtsiActive ? 'rtsi' : 'thinking',
            transcriptPreview:
              state.turnMode === 'voice'
                ? typeof data === 'string'
                  ? data
                  : String(payload?.text ?? '')
                : '',
          }

        case 'rtsi.session': {
          const active = payload?.active !== false
          if (active) {
            return {
              ...state,
              phase: 'rtsi',
              rtsiActive: true,
              rtsiSteps: [
                ...state.rtsiSteps,
                {
                  id: createId('step'),
                  timestamp: Date.now(),
                  kind: 'session',
                  label: 'Browser agent engaged',
                  detail: 'Inspecting page state & tools',
                  status: 'running',
                },
              ],
            }
          }
          return {
            ...state,
            rtsiActive: false,
            phase: state.phase === 'idle' ? 'idle' : 'thinking',
            awaitUser:
              state.awaitUser && state.awaitUser.status === 'pending'
                ? { ...state.awaitUser, status: 'answered' }
                : state.awaitUser,
            rtsiSteps: completeRunningSteps(state.rtsiSteps),
          }
        }

        case 'rtsi.status': {
          const status =
            typeof payload?.status === 'string'
              ? payload.status.trim()
              : typeof data === 'string'
                ? data.trim()
                : ''
          if (!status) return state
          const updatedSteps = [...state.rtsiSteps]
          const lastIdx = updatedSteps.length - 1
          if (lastIdx >= 0 && updatedSteps[lastIdx].status === 'running') {
            updatedSteps[lastIdx] = {
              ...updatedSteps[lastIdx],
              detail: status,
            }
          } else {
            updatedSteps.push({
              id: createId('step'),
              timestamp: Date.now(),
              kind: 'tool',
              label: 'RTSI',
              detail: status,
              status: 'running',
            })
          }
          return {
            ...state,
            phase: 'rtsi',
            rtsiActive: true,
            rtsiSteps: updatedSteps,
          }
        }

        case 'rtsi.ended':
          return {
            ...state,
            rtsiActive: false,
            phase: state.phase === 'idle' ? 'idle' : 'thinking',
            rtsiSteps: completeRunningSteps(state.rtsiSteps),
          }

        case 'rtsi.speak': {
          const phrase =
            typeof data === 'string'
              ? data.trim()
              : String(payload?.text ?? payload?.speak ?? '').trim()
          if (!phrase) return state
          return {
            ...state,
            phase: state.rtsiActive ? 'rtsi' : 'speaking',
            spokenPhrases: [...state.spokenPhrases, phrase],
            rtsiSteps: [
              ...state.rtsiSteps,
              {
                id: createId('step'),
                timestamp: Date.now(),
                kind: 'speak',
                label: 'Voice status',
                detail: phrase,
                status: 'completed',
              },
            ],
          }
        }

        case 'rtsi.await_user': {
          const kind = typeof payload?.kind === 'string' ? payload.kind : 'confirmation'
          const previewRaw = asRecord(payload?.preview)
          const rawFields = Array.isArray(previewRaw?.fields) ? previewRaw.fields : []
          const preview: ConfirmationPreview | undefined = previewRaw
            ? {
                title: String(previewRaw.title || payload?.question || 'Confirm action?'),
                summary: String(previewRaw.summary || ''),
                risk_level: String(previewRaw.risk_level || ''),
                tool_id: String(previewRaw.tool_id || ''),
                target_account:
                  typeof previewRaw.target_account === 'string'
                    ? previewRaw.target_account
                    : undefined,
                target_resource:
                  typeof previewRaw.target_resource === 'string'
                    ? previewRaw.target_resource
                    : undefined,
                fields: rawFields
                  .map((f) => {
                    const rec = asRecord(f)
                    if (!rec) return null
                    return {
                      label: String(rec.label || ''),
                      value: String(rec.value || ''),
                    }
                  })
                  .filter((f): f is { label: string; value: string } => f !== null && f.label.length > 0),
                approve_label:
                  typeof previewRaw.approve_label === 'string' ? previewRaw.approve_label : undefined,
                cancel_label:
                  typeof previewRaw.cancel_label === 'string' ? previewRaw.cancel_label : undefined,
              }
            : undefined
          const question =
            preview?.title ||
            (typeof payload?.question === 'string'
              ? payload.question
              : typeof data === 'string'
                ? data
                : 'Confirmation needed to continue.')
          const timeout_s =
            typeof payload?.timeout_s === 'number' ? payload.timeout_s : 60
          const action_id = typeof payload?.action_id === 'string' ? payload.action_id : undefined
          const approval_token =
            typeof payload?.approval_token === 'string' ? payload.approval_token : undefined
          return {
            ...state,
            phase: 'awaiting_user',
            rtsiActive: true,
            awaitUser: {
              id: createId('await'),
              kind,
              question,
              timeout_s,
              status: 'pending',
              action_id,
              approval_token,
              preview,
            },
            rtsiSteps: [
              ...state.rtsiSteps,
              {
                id: createId('step'),
                timestamp: Date.now(),
                kind: 'await_user',
                label: kind === 'confirmation' ? 'Approval required' : 'Question for you',
                detail: preview?.summary || question,
                status: 'waiting',
              },
            ],
          }
        }

        case 'llm.token': {
          const delta = typeof data === 'string' ? data : ''
          return {
            ...state,
            phase: state.rtsiActive
              ? 'rtsi'
              : state.phase === 'speaking'
                ? 'speaking'
                : 'thinking',
            assistantBuffer: `${state.assistantBuffer}${delta}`,
          }
        }

        case 'llm.final': {
          const finalText = typeof data === 'string' ? data : state.assistantBuffer
          return {
            ...state,
            assistantBuffer: finalText,
          }
        }

        case 'tts.started':
          // Stay in RTSI or awaiting_user if RTSI loop is still running; otherwise mark speaking.
          return {
            ...state,
            phase:
              state.phase === 'rtsi' || state.phase === 'awaiting_user'
                ? state.phase
                : 'speaking',
          }

        case 'tts.completed':
          // Never prematurely reset the turn to idle on tts.completed!
          // Multi-burst RTSI turns emit several tts.started/tts.completed cycles
          // before pipeline.completed finally ends the turn.
          return state

        case 'pipeline.completed':
          return {
            ...state,
            phase: 'idle',
            rtsiActive: false,
            transcriptPreview: '',
            awaitUser:
              state.awaitUser && state.awaitUser.status === 'pending'
                ? { ...state.awaitUser, status: 'answered' }
                : state.awaitUser,
            rtsiSteps: completeRunningSteps(state.rtsiSteps),
          }

        case 'cancelled':
          return {
            ...state,
            phase: 'idle',
            rtsiActive: false,
            transcriptPreview: '',
            awaitUser: null,
            rtsiSteps: completeRunningSteps(state.rtsiSteps),
          }

        case 'error': {
          const code =
            typeof payload?.code === 'string'
              ? payload.code
              : typeof action.event.code === 'string'
                ? action.event.code
                : 'ws_error'
          const message =
            typeof payload?.message === 'string'
              ? payload.message
              : typeof action.event.message === 'string'
                ? action.event.message
                : typeof data === 'string'
                  ? data
                  : 'Something went wrong'
          return {
            ...state,
            phase: 'idle',
            rtsiActive: false,
            transcriptPreview: '',
            awaitUser: null,
            rtsiSteps: state.rtsiSteps.map((s) =>
              s.status === 'running' || s.status === 'waiting'
                ? { ...s, status: 'error' }
                : s,
            ),
            lastError: { code, message },
          }
        }

        default:
          return state
      }
    }

    default:
      return state
  }
}
