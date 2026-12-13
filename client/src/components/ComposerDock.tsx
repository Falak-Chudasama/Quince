import React, { useState, useRef, useEffect } from 'react'
import {
  ArrowUp,
  Square,
  Mic,
  MicOff,
  Brain,
  FileText,
  Volume2,
  VolumeX,
  Globe,
  Cloud,
} from 'lucide-react'
import { BasketSettings, TurnPhase } from '../types/chat'

interface ComposerDockProps {
  turnPhase: TurnPhase
  isRecording: boolean
  isSpeaking?: boolean
  bridgeConnected?: boolean
  micLevel: number
  transcriptPreview: string
  settings: BasketSettings
  prefillPrompt?: string
  onConsumePrefill?: () => void
  onUpdateSettings: (patch: Partial<BasketSettings>) => void
  onSendText: (text: string) => void
  onStartVoice: () => void
  onStopVoice: () => void
  onStopSpeaking?: () => void
  onCancelTurn: () => void
}

const WAVEFORM_MULTIPLIERS = [0.45, 0.85, 1.0, 0.72, 0.5]

const STORAGE_DIRECTIVE_OPTIONS = [
  { tag: '@memory', label: '@memory', hint: 'Save 3rd-person fact to memory' },
  { tag: '@note', label: '@note', hint: 'Save 3rd-person note' },
] as const

function getActiveDirectiveMatch(value: string, caret: number) {
  const before = value.slice(0, caret)
  const match = /(?:^|\s)(@[a-z]*)$/i.exec(before)
  if (!match) return null
  const token = match[1].toLowerCase()
  const suggestions = STORAGE_DIRECTIVE_OPTIONS.filter((opt) =>
    opt.tag.startsWith(token),
  )
  if (suggestions.length === 0 || suggestions.some((opt) => opt.tag === token)) {
    return null
  }
  return {
    start: before.length - match[1].length,
    end: caret,
    suggestions,
  }
}

export const ComposerDock: React.FC<ComposerDockProps> = ({
  turnPhase,
  isRecording,
  isSpeaking = false,
  bridgeConnected = false,
  micLevel,
  transcriptPreview,
  settings,
  prefillPrompt,
  onConsumePrefill,
  onUpdateSettings,
  onSendText,
  onStartVoice,
  onStopVoice,
  onStopSpeaking,
  onCancelTurn,
}) => {
  const [input, setInput] = useState('')
  const [caretPos, setCaretPos] = useState(0)
  const [hasOverflow, setHasOverflow] = useState(false)
  const textareaRef = useRef<HTMLTextAreaElement>(null)
  const activeDirective = getActiveDirectiveMatch(input, caretPos)

  const isGenerating =
    turnPhase === 'thinking' ||
    turnPhase === 'rtsi' ||
    turnPhase === 'transcribing'

  const showStopButton =
    isGenerating ||
    isSpeaking ||
    turnPhase === 'speaking' ||
    (turnPhase === 'awaiting_user' && !input.trim())

  useEffect(() => {
    if (prefillPrompt) {
      setInput(prefillPrompt)
      onConsumePrefill?.()
      window.setTimeout(() => {
        textareaRef.current?.focus()
      }, 20)
    }
  }, [prefillPrompt, onConsumePrefill])

  useEffect(() => {
    const el = textareaRef.current
    if (!el) return
    el.style.height = 'auto'
    const nextHeight = Math.min(el.scrollHeight, 196)
    el.style.height = `${nextHeight}px`
    setHasOverflow(el.scrollHeight > 196)
  }, [input])

  const handleSend = () => {
    const trimmed = input.trim()
    if (!trimmed) return
    setInput('')
    if (textareaRef.current) {
      textareaRef.current.style.height = 'auto'
    }
    onSendText(trimmed)
  }

  const applyDirectiveSuggestion = (tag: string) => {
    if (!activeDirective) return
    const nextValue = `${input.slice(0, activeDirective.start)}${tag} ${input.slice(activeDirective.end)}`
    const nextCaret = activeDirective.start + tag.length + 1
    setInput(nextValue)
    setCaretPos(nextCaret)
    window.requestAnimationFrame(() => {
      const el = textareaRef.current
      if (el) {
        el.focus()
        el.setSelectionRange(nextCaret, nextCaret)
      }
    })
  }

  const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === 'Tab' && activeDirective && activeDirective.suggestions.length > 0) {
      e.preventDefault()
      applyDirectiveSuggestion(activeDirective.suggestions[0].tag)
      return
    }
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault()
      if (input.trim() && (!isGenerating || isSpeaking)) {
        handleSend()
      }
    }
  }

  return (
    <div className="pointer-events-none absolute bottom-0 inset-x-0 px-3 sm:px-6 pb-4 pt-6 bg-gradient-to-t from-[#F8F9F5] via-[#F8F9F5]/90 to-transparent dark:from-[#121310] dark:via-[#121310]/90 z-20">
      <div className="pointer-events-auto mx-auto max-w-3xl">
        {(isRecording || transcriptPreview) && (
          <div className="mb-2 mx-auto w-fit max-w-full rounded-full glass-capsule border border-black/[0.08] dark:border-white/[0.12] px-3.5 py-1.5 flex items-center gap-2.5 text-xs shadow-soft">
            {isRecording && (
              <div className="flex items-center gap-0.5 h-3.5" aria-hidden="true">
                {WAVEFORM_MULTIPLIERS.map((mult, idx) => {
                  const pct = Math.max(22, Math.min(100, Math.round(micLevel * 100 * mult)))
                  return (
                    <span
                      key={idx}
                      style={{ height: `${pct}%` }}
                      className="w-0.5 rounded-full bg-rose-500 transition-[height] duration-75"
                    />
                  )
                })}
              </div>
            )}
            <span className="font-mono text-[11px] text-stone-700 dark:text-stone-200 truncate max-w-sm">
              {transcriptPreview || 'Listening…'}
            </span>
          </div>
        )}

        {activeDirective && (
          <div className="mb-1.5 flex items-center gap-1.5 px-1" role="listbox" aria-label="Directive suggestions">
            {activeDirective.suggestions.map((opt) => (
              <button
                key={opt.tag}
                type="button"
                onClick={() => applyDirectiveSuggestion(opt.tag)}
                className="btn-interactive focus-ring inline-flex items-center gap-1.5 rounded-full glass-capsule border border-black/[0.08] dark:border-white/[0.12] px-2.5 py-1 text-[11px] font-medium text-stone-800 dark:text-stone-100 shadow-soft hover:border-quince-400/60"
                title={`${opt.hint} (Tab)`}
              >
                <span className="font-mono text-quince-600 dark:text-quince-300">{opt.tag}</span>
                <span className="text-stone-500 dark:text-stone-400">{opt.hint}</span>
              </button>
            ))}
          </div>
        )}

        <div className="rounded-3xl glass-panel border border-black/[0.08] dark:border-white/[0.11] shadow-glass px-3.5 pt-2.5 pb-2 transition-shadow focus-within:border-quince-400/60 dark:focus-within:border-quince-400/50">
          <textarea
            ref={textareaRef}
            rows={1}
            value={input}
            onChange={(e) => {
              setInput(e.target.value)
              setCaretPos(e.target.selectionStart ?? e.target.value.length)
            }}
            onClick={(e) =>
              setCaretPos(e.currentTarget.selectionStart ?? input.length)
            }
            onKeyUp={(e) =>
              setCaretPos(e.currentTarget.selectionStart ?? input.length)
            }
            onKeyDown={handleKeyDown}
            placeholder={
              turnPhase === 'awaiting_user'
                ? 'Reply to Quince…'
                : 'Message Quince'
            }
            aria-label="Message Quince"
            className={`w-full max-h-[196px] resize-none bg-transparent px-1.5 py-1 text-[15px] leading-relaxed text-stone-950 dark:text-stone-50 placeholder:text-stone-400 dark:placeholder:text-stone-500 focus:outline-none ${
              hasOverflow ? 'overflow-y-auto' : 'overflow-y-hidden'
            }`}
          />

          <div className="mt-1.5 flex items-center justify-between gap-2 pt-1">
            {/* Compact Context & Voice Toggles */}
            <div className="flex items-center gap-1 overflow-x-auto [scrollbar-width:none]">
              <button
                type="button"
                onClick={() =>
                  onUpdateSettings({ retrieveChat: !settings.retrieveChat })
                }
                className={`btn-interactive focus-ring inline-flex items-center gap-1 rounded-full px-2.5 py-1 text-[11px] font-medium border transition ${
                  settings.retrieveChat
                    ? 'border-quince-400/45 bg-quince-100/70 dark:bg-quince-400/15 text-quince-600 dark:text-quince-300'
                    : 'border-black/[0.06] dark:border-white/[0.08] text-stone-500 dark:text-stone-400 hover:text-stone-800 dark:hover:text-stone-200'
                }`}
                title="Include chat memory retrieval"
              >
                <Brain className="h-3 w-3" />
                <span>Memory</span>
              </button>

              <button
                type="button"
                onClick={() =>
                  onUpdateSettings({ retrieveNotes: !settings.retrieveNotes })
                }
                className={`btn-interactive focus-ring inline-flex items-center gap-1 rounded-full px-2.5 py-1 text-[11px] font-medium border transition ${
                  settings.retrieveNotes
                    ? 'border-quince-leaf/50 bg-quince-leaf/15 text-quince-leaf-dark dark:text-quince-leaf'
                    : 'border-black/[0.06] dark:border-white/[0.08] text-stone-500 dark:text-stone-400 hover:text-stone-800 dark:hover:text-stone-200'
                }`}
                title="Include Basket notes RAG"
              >
                <FileText className="h-3 w-3" />
                <span>Notes</span>
              </button>

              <button
                type="button"
                onClick={() => {
                  const nextVal = !settings.synthesizeSpeech
                  onUpdateSettings({ synthesizeSpeech: nextVal })
                  if (!nextVal) {
                    onStopSpeaking?.()
                  }
                }}
                className={`btn-interactive focus-ring inline-flex items-center gap-1 rounded-full px-2.5 py-1 text-[11px] font-medium border transition ${
                  settings.synthesizeSpeech
                    ? 'border-stone-900/20 dark:border-white/25 bg-stone-900/[0.06] dark:bg-white/[0.08] text-stone-900 dark:text-white'
                    : 'border-black/[0.06] dark:border-white/[0.08] text-stone-500 dark:text-stone-400 hover:text-stone-800 dark:hover:text-stone-200'
                }`}
                title="Auto-speak replies via TTS"
              >
                {settings.synthesizeSpeech ? (
                  <Volume2 className="h-3 w-3" />
                ) : (
                  <VolumeX className="h-3 w-3" />
                )}
                <span>Voice reply</span>
              </button>

              <button
                type="button"
                onClick={() =>
                  onUpdateSettings({ rtsiEnabled: !settings.rtsiEnabled })
                }
                className={`btn-interactive focus-ring inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-[11px] font-medium border transition ${
                  settings.rtsiEnabled
                    ? 'border-quince-400/50 bg-quince-100/75 dark:bg-quince-400/15 text-quince-600 dark:text-quince-300'
                    : 'border-black/[0.06] dark:border-white/[0.08] text-stone-500 dark:text-stone-400 hover:text-stone-800 dark:hover:text-stone-200'
                }`}
                title={
                  bridgeConnected
                    ? 'RTSI Chrome control (extension connected)'
                    : 'RTSI Chrome control (extension not connected)'
                }
                aria-pressed={settings.rtsiEnabled}
              >
                <Globe className="h-3 w-3" />
                <span>RTSI</span>
                <span
                  className={`h-1.5 w-1.5 rounded-full ${
                    bridgeConnected
                      ? 'bg-quince-leaf'
                      : 'bg-stone-400 dark:bg-stone-500'
                  }`}
                  aria-label={bridgeConnected ? 'Extension connected' : 'Extension disconnected'}
                />
              </button>

              <button
                type="button"
                onClick={() =>
                  onUpdateSettings({ cloud: !settings.cloud })
                }
                className={`btn-interactive focus-ring inline-flex items-center gap-1 rounded-full px-2.5 py-1 text-[11px] font-medium border transition ${
                  settings.cloud
                    ? 'border-quince-400/50 bg-quince-100/75 dark:bg-quince-400/15 text-quince-600 dark:text-quince-300'
                    : 'border-black/[0.06] dark:border-white/[0.08] text-stone-500 dark:text-stone-400 hover:text-stone-800 dark:hover:text-stone-200'
                }`}
                title="Use Gemini API for all text generation"
                aria-pressed={Boolean(settings.cloud)}
              >
                <Cloud className="h-3 w-3" />
                <span>Cloud</span>
              </button>
            </div>

            {/* Mic + Send/Stop Morph */}
            <div className="flex items-center gap-1.5 shrink-0">
              <button
                type="button"
                onClick={isRecording ? onStopVoice : onStartVoice}
                disabled={isGenerating && !isSpeaking && !isRecording}
                className={`btn-interactive focus-ring inline-flex items-center justify-center h-8 w-8 rounded-full border transition ${
                  isRecording
                    ? 'bg-rose-500 border-rose-500 text-white shadow-soft'
                    : 'border-black/[0.07] dark:border-white/[0.10] bg-stone-100/80 dark:bg-stone-850 text-stone-700 dark:text-stone-200 hover:bg-stone-200/80 dark:hover:bg-stone-800 disabled:opacity-40'
                }`}
                title={isRecording ? 'Stop recording' : 'Start voice input'}
                aria-label={isRecording ? 'Stop recording' : 'Start voice input'}
              >
                {isRecording ? (
                  <MicOff className="h-4 w-4" />
                ) : (
                  <Mic className="h-4 w-4" />
                )}
              </button>

              {showStopButton ? (
                <button
                  type="button"
                  onClick={onCancelTurn}
                  className="btn-interactive focus-ring inline-flex items-center justify-center h-8 w-8 rounded-full bg-stone-950 text-white dark:bg-white dark:text-stone-950 hover:opacity-90"
                  title="Stop (Esc)"
                  aria-label="Stop"
                >
                  <Square className="h-3.5 w-3.5 fill-current" />
                </button>
              ) : (
                <button
                  type="button"
                  onClick={handleSend}
                  disabled={!input.trim()}
                  className="btn-interactive focus-ring inline-flex items-center justify-center h-8 w-8 rounded-full bg-stone-950 text-white dark:bg-quince-400 dark:text-stone-950 disabled:opacity-30 hover:opacity-90"
                  title="Send message (Enter)"
                  aria-label="Send message"
                >
                  <ArrowUp className="h-4 w-4 stroke-[2.25]" />
                </button>
              )}
            </div>
          </div>
        </div>
      </div>
    </div>
  )
}
