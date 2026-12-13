export type Role = 'user' | 'assistant' | 'system'

export type ThemePreference = 'light' | 'dark' | 'system'

export type SocketConnectionState =
  | 'connecting'
  | 'connected'
  | 'reconnecting'
  | 'disconnected'

export type TurnPhase =
  | 'idle'
  | 'listening'
  | 'transcribing'
  | 'thinking'
  | 'rtsi'
  | 'awaiting_user'
  | 'speaking'

export interface RtsiStep {
  id: string
  timestamp: number
  kind: 'session' | 'speak' | 'await_user' | 'tool' | 'info'
  label: string
  detail?: string
  status: 'running' | 'completed' | 'waiting' | 'error'
}

export interface ConfirmationPreviewField {
  label: string
  value: string
}

export interface ConfirmationPreview {
  title: string
  summary: string
  risk_level: string
  tool_id: string
  target_account?: string
  target_resource?: string
  fields: ConfirmationPreviewField[]
  approve_label?: string
  cancel_label?: string
}

export interface AwaitUserPrompt {
  id: string
  kind: 'confirmation' | 'question' | string
  question: string
  timeout_s?: number
  status: 'pending' | 'answered' | 'expired'
  answer?: string
  action_id?: string
  approval_token?: string
  preview?: ConfirmationPreview
}

export interface GoogleWorkspaceServiceStatus {
  id: string
  label: string
  description: string
  enabled: boolean
  status: 'connected' | 'needs_authorization' | 'disabled' | 'not_connected' | string
  missing_scopes: string[]
}

export interface GoogleWorkspaceStatus {
  oauth_configured: boolean
  status: 'connected' | 'needs_reauth' | 'disconnected' | string
  token_status: 'valid' | 'expired' | 'revoked' | 'missing' | string
  needs_reauth: boolean
  account: {
    email?: string
    name?: string
    picture?: string
  } | null
  granted_scopes: string[]
  last_auth_at: string | null
  last_error: string
  services: GoogleWorkspaceServiceStatus[]
}

export interface IntegrationAuthAlert {
  provider: string
  service: string
  error: string
  message: string
  missing_scopes: string[]
}

export interface ChatMessage {
  id: string
  role: Role
  content: string
  createdAt: number
  isStreaming?: boolean
  stopped?: boolean
  error?: string
  rtsiSteps?: RtsiStep[]
  awaitUser?: AwaitUserPrompt
  spokenPhrases?: string[]
  metadata?: {
    model?: string
    durationMs?: number
    fromVoice?: boolean
  }
}

export interface Conversation {
  id: string
  title: string
  pinned: boolean
  createdAt: number
  updatedAt: number
  messages: ChatMessage[]
}

export interface ConversationGroup {
  label: string
  items: Conversation[]
}

export interface BasketSettings {
  model: string
  voice: string
  retrieveChat: boolean
  retrieveNotes: boolean
  synthesizeSpeech: boolean
  rtsiEnabled: boolean
  cloud?: boolean
  temperature: number
  maxTokens: number
}

export interface TelemetrySnapshot {
  basketReachable: boolean
  quinceReachable: boolean
  bridgeConnected: boolean
  availableModels: string[]
  activeModel: string
  lastCheckedAt: number
}
