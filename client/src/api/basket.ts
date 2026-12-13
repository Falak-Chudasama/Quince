import { BASKET_API_URL, QUINCE_API_URL } from './config'
import { Conversation, GoogleWorkspaceStatus, TelemetrySnapshot } from '../types/chat'

async function fetchWithTimeout(
  url: string,
  init: RequestInit = {},
  timeoutMs = 4500,
): Promise<Response> {
  const controller = new AbortController()
  const timer = globalThis.setTimeout(() => controller.abort(), timeoutMs)
  try {
    return await fetch(url, { ...init, signal: controller.signal })
  } finally {
    globalThis.clearTimeout(timer)
  }
}

export async function fetchAvailableModels(): Promise<string[]> {
  try {
    const res = await fetchWithTimeout(`${BASKET_API_URL}/llm/models`)
    if (!res.ok) return []
    const payload = await res.json()
    if (Array.isArray(payload)) {
      return payload.map((item) =>
        typeof item === 'string' ? item : String(item?.id || item?.name || ''),
      ).filter(Boolean)
    }
    if (Array.isArray(payload?.models)) {
      return payload.models
        .map((item: unknown) =>
          typeof item === 'string'
            ? item
            : String((item as Record<string, unknown>)?.id || (item as Record<string, unknown>)?.name || ''),
        )
        .filter(Boolean)
    }
    if (Array.isArray(payload?.data)) {
      return payload.data
        .map((item: unknown) =>
          typeof item === 'string'
            ? item
            : String((item as Record<string, unknown>)?.id || (item as Record<string, unknown>)?.name || ''),
        )
        .filter(Boolean)
    }
    return []
  } catch {
    return []
  }
}

export async function fetchTelemetrySnapshot(
  currentModel: string,
): Promise<TelemetrySnapshot> {
  let basketReachable = false
  let quinceReachable = false
  let bridgeConnected = false
  let availableModels: string[] = []
  let activeModel = currentModel

  try {
    const res = await fetchWithTimeout(`${BASKET_API_URL}/llm/models`, {}, 3000)
    if (res.ok) {
      basketReachable = true
      const data = await res.json()
      const list = Array.isArray(data?.models)
        ? data.models
        : Array.isArray(data?.data)
          ? data.data
          : Array.isArray(data)
            ? data
            : []
      availableModels = list
        .map((item: unknown) =>
          typeof item === 'string'
            ? item
            : String((item as Record<string, unknown>)?.id || (item as Record<string, unknown>)?.name || ''),
        )
        .filter(Boolean)
      if (!activeModel && availableModels.length > 0) {
        activeModel = availableModels[0]
      }
      if (typeof data?.active_model === 'string' && data.active_model) {
        activeModel = data.active_model
      }
    }
  } catch {
    basketReachable = false
  }

  try {
    const res = await fetchWithTimeout(`${QUINCE_API_URL}/health`, {}, 2000)
    quinceReachable = res.ok
  } catch {
    quinceReachable = false
  }

  try {
    const res = await fetchWithTimeout(`${BASKET_API_URL}/rtsi/status`, {}, 2000)
    if (res.ok) {
      const data = await res.json()
      bridgeConnected = Boolean(data?.bridge_connected)
    }
  } catch {
    bridgeConnected = false
  }

  return {
    basketReachable,
    quinceReachable,
    bridgeConnected,
    availableModels,
    activeModel,
    lastCheckedAt: Date.now(),
  }
}

export interface StreamSseHandlers {
  onDelta: (token: string) => void
  onFinal: (text: string) => void
  onDone: () => void
  onError: (message: string) => void
}

export async function streamTextChatSse(
  body: Record<string, unknown>,
  handlers: StreamSseHandlers,
  signal: AbortSignal,
): Promise<void> {
  const res = await fetch(`${BASKET_API_URL}/chat/text`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
    signal,
  })

  if (!res.ok || !res.body) {
    throw new Error(`HTTP ${res.status} from Basket /chat/text`)
  }

  const reader = res.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''

  while (true) {
    const { done, value } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true })
    const lines = buffer.split(/\r?\n/)
    buffer = lines.pop() ?? ''

    for (const rawLine of lines) {
      const line = rawLine.trim()
      if (!line.startsWith('data:')) continue
      const jsonStr = line.slice(5).trim()
      if (!jsonStr || jsonStr === '[DONE]') continue
      try {
        const evt = JSON.parse(jsonStr) as { type?: string; data?: unknown; message?: unknown }
        if (evt.type === 'llm.token' && typeof evt.data === 'string') {
          handlers.onDelta(evt.data)
        } else if (evt.type === 'llm.final' && typeof evt.data === 'string') {
          handlers.onFinal(evt.data)
        } else if (evt.type === 'error') {
          const msg =
            typeof evt.data === 'object' && evt.data && 'message' in evt.data
              ? String((evt.data as { message?: unknown }).message)
              : typeof evt.message === 'string' && evt.message
                ? evt.message
                : 'Something went wrong'
          handlers.onError(msg)
        }
      } catch {
        // ignore partial lines
      }
    }
  }
  handlers.onDone()
}

export async function fetchTtsAudio(
  text: string,
  _voice = 'jane',
  temperature = 0.5,
): Promise<{ blob: Blob | null; error?: string }> {
  const normalizedVoice = 'jane'
  try {
    const res = await fetchWithTimeout(
      `${BASKET_API_URL}/tts/synthesize`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          text,
          voice: normalizedVoice,
          temperature,
          stream: false,
        }),
      },
      30000,
    )
    if (!res.ok) {
      return { blob: null, error: `Basket TTS returned HTTP ${res.status}` }
    }
    const blob = await res.blob()
    if (!blob || blob.size === 0) {
      return { blob: null, error: 'Basket TTS returned empty audio.' }
    }
    return { blob }
  } catch (err) {
    return {
      blob: null,
      error:
        err instanceof Error
          ? `Basket TTS request failed: ${err.message}`
          : 'Basket TTS service is unreachable.',
    }
  }
}

export async function fetchGoogleWorkspaceStatus(): Promise<GoogleWorkspaceStatus | null> {
  try {
    const res = await fetchWithTimeout(`${BASKET_API_URL}/integrations/google/status`, {}, 4500)
    if (!res.ok) return null
    return (await res.json()) as GoogleWorkspaceStatus
  } catch {
    return null
  }
}

export async function startGoogleWorkspaceAuth(options?: {
  services?: string[]
  includeOrgDirectory?: boolean
  action?: 'connect' | 'reauthorize'
}): Promise<{ authUrl?: string; error?: string }> {
  try {
    const endpoint =
      options?.action === 'reauthorize'
        ? `${BASKET_API_URL}/integrations/google/reauthorize`
        : `${BASKET_API_URL}/integrations/google/authorize`
    const res = await fetchWithTimeout(
      endpoint,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          fruit: 'quince',
          services: options?.services,
          include_org_directory: Boolean(options?.includeOrgDirectory),
          action: options?.action || 'connect',
        }),
      },
      6000,
    )
    const data = (await res.json().catch(() => ({}))) as { auth_url?: string; detail?: string }
    if (!res.ok || !data.auth_url) {
      return { error: data.detail || `Failed to start Google authorization (HTTP ${res.status})` }
    }
    return { authUrl: data.auth_url }
  } catch (err) {
    return {
      error: err instanceof Error ? err.message : 'Unable to contact Basket authorization endpoint.',
    }
  }
}

export async function disconnectGoogleWorkspace(): Promise<GoogleWorkspaceStatus | null> {
  try {
    const res = await fetchWithTimeout(
      `${BASKET_API_URL}/integrations/google/disconnect`,
      { method: 'POST' },
      6000,
    )
    if (!res.ok) return null
    return (await res.json()) as GoogleWorkspaceStatus
  } catch {
    return null
  }
}

export interface QuinceSharedState {
  cloud: boolean
  active_chat_id: string | null
  updated_at?: number
  conversations: Conversation[]
}

export async function fetchQuinceSharedState(): Promise<QuinceSharedState | null> {
  try {
    const res = await fetchWithTimeout(`${BASKET_API_URL}/quince/state`, {}, 4000)
    if (!res.ok) return null
    return (await res.json()) as QuinceSharedState
  } catch {
    return null
  }
}

export async function updateQuinceSharedState(patch: {
  cloud?: boolean
  active_chat_id?: string | null
}): Promise<{ cloud: boolean; active_chat_id: string | null } | null> {
  try {
    const res = await fetchWithTimeout(
      `${BASKET_API_URL}/quince/state`,
      {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(patch),
      },
      4000,
    )
    if (!res.ok) return null
    return (await res.json()) as { cloud: boolean; active_chat_id: string | null }
  } catch {
    return null
  }
}

export async function upsertSharedConversation(conv: Conversation): Promise<void> {
  try {
    await fetchWithTimeout(
      `${BASKET_API_URL}/quince/conversations/${encodeURIComponent(conv.id)}`,
      {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(conv),
      },
      4000,
    )
  } catch {
    // non-fatal background sync
  }
}

export async function deleteSharedConversation(chatId: string): Promise<void> {
  try {
    await fetchWithTimeout(
      `${BASKET_API_URL}/quince/conversations/${encodeURIComponent(chatId)}`,
      { method: 'DELETE' },
      4000,
    )
  } catch {
    // non-fatal background sync
  }
}

export async function syncSharedConversations(
  conversations: Conversation[],
): Promise<QuinceSharedState | null> {
  try {
    const res = await fetchWithTimeout(
      `${BASKET_API_URL}/quince/conversations/sync`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ conversations }),
      },
      5000,
    )
    if (!res.ok) return null
    return (await res.json()) as QuinceSharedState
  } catch {
    return null
  }
}

export async function toggleGoogleWorkspaceService(
  service: string,
  enabled: boolean,
): Promise<GoogleWorkspaceStatus | null> {
  try {
    const res = await fetchWithTimeout(
      `${BASKET_API_URL}/integrations/google/services`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ service, enabled }),
      },
      5000,
    )
    if (!res.ok) return null
    return (await res.json()) as GoogleWorkspaceStatus
  } catch {
    return null
  }
}
