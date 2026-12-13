import { useState, useCallback, useMemo, useEffect, useRef } from 'react'
import { ChatMessage, Conversation, ConversationGroup } from '../types/chat'
import { createId, deriveConversationTitle } from '../lib/utils'

const CONVERSATIONS_STORAGE_KEY = 'quince_conversations_v1'
const ACTIVE_ID_STORAGE_KEY = 'quince_active_conversation_v1'

function isPersistableAssistantMessage(msg: ChatMessage): boolean {
  return (
    msg.role === 'assistant' &&
    !msg.isStreaming &&
    !msg.error &&
    msg.content.trim().length > 0
  )
}

function loadStoredConversations(): Conversation[] {
  if (typeof window === 'undefined') return []
  try {
    const raw = window.localStorage.getItem(CONVERSATIONS_STORAGE_KEY)
    if (!raw) return []
    const parsed = JSON.parse(raw)
    if (!Array.isArray(parsed)) return []
    return parsed
      .filter(
        (c): c is Conversation =>
          typeof c?.id === 'string' &&
          Array.isArray(c?.messages) &&
          c.messages.some(isPersistableAssistantMessage),
      )
      .map((c) => ({
        ...c,
        messages: c.messages.map((m) => ({ ...m, isStreaming: false })),
      }))
  } catch {
    return []
  }
}

function loadStoredActiveId(conversations: Conversation[]): string | null {
  if (typeof window === 'undefined') return null
  try {
    const id = window.localStorage.getItem(ACTIVE_ID_STORAGE_KEY)
    if (id && conversations.some((c) => c.id === id)) return id
  } catch {
    // ignore
  }
  return conversations[0]?.id ?? null
}

export function groupConversations(
  conversations: Conversation[],
  now = Date.now(),
): ConversationGroup[] {
  const startOfToday = new Date(now)
  startOfToday.setHours(0, 0, 0, 0)
  const todayMs = startOfToday.getTime()
  const yesterdayMs = todayMs - 86_400_000
  const sevenDaysMs = todayMs - 7 * 86_400_000

  const pinned: Conversation[] = []
  const today: Conversation[] = []
  const yesterday: Conversation[] = []
  const previous7Days: Conversation[] = []
  const older: Conversation[] = []

  const sorted = [...conversations].sort((a, b) => b.updatedAt - a.updatedAt)

  for (const conv of sorted) {
    if (conv.pinned) {
      pinned.push(conv)
    } else if (conv.updatedAt >= todayMs) {
      today.push(conv)
    } else if (conv.updatedAt >= yesterdayMs) {
      yesterday.push(conv)
    } else if (conv.updatedAt >= sevenDaysMs) {
      previous7Days.push(conv)
    } else {
      older.push(conv)
    }
  }

  const groups: ConversationGroup[] = []
  if (pinned.length > 0) groups.push({ label: 'Pinned', items: pinned })
  if (today.length > 0) groups.push({ label: 'Today', items: today })
  if (yesterday.length > 0) groups.push({ label: 'Yesterday', items: yesterday })
  if (previous7Days.length > 0) groups.push({ label: 'Previous 7 Days', items: previous7Days })
  if (older.length > 0) groups.push({ label: 'Older', items: older })
  return groups
}

export function useConversations() {
  const [conversations, setConversations] = useState<Conversation[]>(loadStoredConversations)
  const [draftConversation, setDraftConversation] = useState<Conversation | null>(null)
  const draftRef = useRef<Conversation | null>(null)
  const [activeId, setActiveIdState] = useState<string | null>(() =>
    loadStoredActiveId(loadStoredConversations()),
  )

  useEffect(() => {
    try {
      window.localStorage.setItem(CONVERSATIONS_STORAGE_KEY, JSON.stringify(conversations))
    } catch {
      // ignore storage quota errors
    }
  }, [conversations])

  useEffect(() => {
    try {
      const persistedActive = activeId && conversations.some((c) => c.id === activeId)
      if (persistedActive) {
        window.localStorage.setItem(ACTIVE_ID_STORAGE_KEY, activeId)
      } else {
        window.localStorage.removeItem(ACTIVE_ID_STORAGE_KEY)
      }
    } catch {
      // ignore
    }
  }, [activeId, conversations])

  const setActiveId = useCallback((id: string | null) => {
    if (draftRef.current && draftRef.current.id !== id) {
      draftRef.current = null
      setDraftConversation(null)
    }
    setActiveIdState(id)
  }, [])

  const activeConversation = useMemo(() => {
    const persisted = conversations.find((c) => c.id === activeId)
    if (persisted) return persisted
    if (draftConversation && draftConversation.id === activeId) return draftConversation
    return null
  }, [conversations, draftConversation, activeId])

  const groupedConversations = useMemo(
    () => groupConversations(conversations),
    [conversations],
  )

  const createConversation = useCallback((initialTitle = 'New Chat'): Conversation => {
    const now = Date.now()
    const created: Conversation = {
      id: createId('chat'),
      title: initialTitle,
      pinned: false,
      createdAt: now,
      updatedAt: now,
      messages: [],
    }
    draftRef.current = created
    setDraftConversation(created)
    setActiveIdState(created.id)
    return created
  }, [])

  const startNewDraft = useCallback(() => {
    draftRef.current = null
    setDraftConversation(null)
    setActiveIdState(null)
  }, [])

  const ensureConversation = useCallback(
    (seedPrompt?: string): Conversation => {
      if (activeId) {
        const existing = conversations.find((c) => c.id === activeId)
        if (existing) return existing
        if (draftRef.current && draftRef.current.id === activeId) {
          return draftRef.current
        }
      }
      const title = seedPrompt ? deriveConversationTitle(seedPrompt) : 'New Chat'
      return createConversation(title)
    },
    [activeId, conversations, createConversation],
  )

  const appendMessage = useCallback((conversationId: string, message: ChatMessage) => {
    if (draftRef.current && draftRef.current.id === conversationId) {
      const conv = draftRef.current
      const isFirstUserMsg =
        conv.messages.length === 0 && message.role === 'user' && conv.title === 'New Chat'
      const updatedDraft: Conversation = {
        ...conv,
        title: isFirstUserMsg ? deriveConversationTitle(message.content) : conv.title,
        updatedAt: Date.now(),
        messages: [...conv.messages, message],
      }
      if (updatedDraft.messages.some(isPersistableAssistantMessage)) {
        draftRef.current = null
        setDraftConversation(null)
        setConversations((prev) => [updatedDraft, ...prev])
      } else {
        draftRef.current = updatedDraft
        setDraftConversation(updatedDraft)
      }
      return
    }

    setConversations((prev) =>
      prev.map((conv) => {
        if (conv.id !== conversationId) return conv
        const isFirstUserMsg =
          conv.messages.length === 0 && message.role === 'user' && conv.title === 'New Chat'
        return {
          ...conv,
          title: isFirstUserMsg ? deriveConversationTitle(message.content) : conv.title,
          updatedAt: Date.now(),
          messages: [...conv.messages, message],
        }
      }),
    )
  }, [])

  const updateMessage = useCallback(
    (
      conversationId: string,
      messageId: string,
      updater: (msg: ChatMessage) => ChatMessage,
    ) => {
      if (draftRef.current && draftRef.current.id === conversationId) {
        const conv = draftRef.current
        let touched = false
        const nextMessages = conv.messages.map((msg) => {
          if (msg.id !== messageId) return msg
          touched = true
          return updater(msg)
        })
        if (!touched) return
        const firstUserMsg = nextMessages[0]
        const nextTitle =
          conv.title === 'Voice Session' &&
          firstUserMsg?.role === 'user' &&
          firstUserMsg.content &&
          firstUserMsg.content !== 'Listening...'
            ? deriveConversationTitle(firstUserMsg.content)
            : conv.title
        const updatedDraft: Conversation = {
          ...conv,
          title: nextTitle,
          updatedAt: Date.now(),
          messages: nextMessages,
        }
        if (updatedDraft.messages.some(isPersistableAssistantMessage)) {
          draftRef.current = null
          setDraftConversation(null)
          setConversations((prev) => [
            updatedDraft,
            ...prev.filter((c) => c.id !== updatedDraft.id),
          ])
        } else {
          draftRef.current = updatedDraft
          setDraftConversation(updatedDraft)
        }
        return
      }

      setConversations((prev) =>
        prev.map((conv) => {
          if (conv.id !== conversationId) return conv
          let touched = false
          const nextMessages = conv.messages.map((msg) => {
            if (msg.id !== messageId) return msg
            touched = true
            return updater(msg)
          })
          if (!touched) return conv
          const firstUserMsg = nextMessages[0]
          const nextTitle =
            conv.title === 'Voice Session' &&
            firstUserMsg?.role === 'user' &&
            firstUserMsg.content &&
            firstUserMsg.content !== 'Listening...'
              ? deriveConversationTitle(firstUserMsg.content)
              : conv.title
          return { ...conv, title: nextTitle, updatedAt: Date.now(), messages: nextMessages }
        }),
      )
    },
    [],
  )

  const truncateFromMessage = useCallback((conversationId: string, messageId: string) => {
    if (draftRef.current && draftRef.current.id === conversationId) {
      const conv = draftRef.current
      const idx = conv.messages.findIndex((m) => m.id === messageId)
      if (idx === -1) return
      const updatedDraft: Conversation = {
        ...conv,
        updatedAt: Date.now(),
        messages: conv.messages.slice(0, idx),
      }
      draftRef.current = updatedDraft
      setDraftConversation(updatedDraft)
      return
    }

    setConversations((prev) =>
      prev.map((conv) => {
        if (conv.id !== conversationId) return conv
        const idx = conv.messages.findIndex((m) => m.id === messageId)
        if (idx === -1) return conv
        return {
          ...conv,
          updatedAt: Date.now(),
          messages: conv.messages.slice(0, idx),
        }
      }),
    )
  }, [])

  const renameConversation = useCallback((conversationId: string, title: string) => {
    const trimmed = title.trim()
    if (!trimmed) return
    if (draftRef.current && draftRef.current.id === conversationId) {
      const updatedDraft = { ...draftRef.current, title: trimmed }
      draftRef.current = updatedDraft
      setDraftConversation(updatedDraft)
      return
    }
    setConversations((prev) =>
      prev.map((conv) =>
        conv.id === conversationId ? { ...conv, title: trimmed } : conv,
      ),
    )
  }, [])

  const togglePinConversation = useCallback((conversationId: string) => {
    setConversations((prev) =>
      prev.map((conv) =>
        conv.id === conversationId ? { ...conv, pinned: !conv.pinned } : conv,
      ),
    )
  }, [])

  const deleteConversation = useCallback(
    (conversationId: string) => {
      if (draftRef.current && draftRef.current.id === conversationId) {
        draftRef.current = null
        setDraftConversation(null)
        setActiveIdState(conversations[0]?.id ?? null)
        return
      }
      setConversations((prev) => prev.filter((c) => c.id !== conversationId))
      setActiveIdState((prevActive) => {
        if (prevActive !== conversationId) return prevActive
        const remaining = conversations.filter((c) => c.id !== conversationId)
        return remaining[0]?.id ?? null
      })
    },
    [conversations],
  )

  return {
    conversations,
    groupedConversations,
    activeId,
    activeConversation,
    setActiveId,
    startNewDraft,
    createConversation,
    ensureConversation,
    appendMessage,
    updateMessage,
    truncateFromMessage,
    renameConversation,
    togglePinConversation,
    deleteConversation,
  }
}
