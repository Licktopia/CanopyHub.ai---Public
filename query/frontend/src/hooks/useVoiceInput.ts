/**
 * useVoiceInput — Deepgram Nova-3 browser-direct streaming transcription.
 *
 * Manages the full voice input lifecycle:
 *   1. MediaRecorder availability check (iOS 14.3+ guard)
 *   2. Microphone permission request
 *   3. Short-lived token + keyterm fetch from our backend
 *   4. WebSocket connection directly to Deepgram Nova-3
 *   5. Audio streaming via MediaRecorder
 *   6. Interim and final transcript delivery
 *   7. Auto-stop on utterance end (UtteranceEnd event)
 *   8. Cleanup on unmount or explicit stop()
 *
 * Why browser-direct to Deepgram:
 *   Proxying audio through our backend would add latency and waste ECS
 *   bandwidth. Deepgram's short-lived token system is designed for this
 *   pattern — the token only needs to stay valid long enough to open the
 *   WebSocket (30 seconds), after which the session is unlimited.
 *
 * Error handling:
 *   getUserMedia errors are mapped to user-facing messages before calling
 *   onError. DB or Deepgram failures fall back gracefully rather than
 *   leaving the mic button in a broken state.
 */
import { useState, useRef, useEffect, useCallback } from 'react'
import { fetchVoiceToken } from '@/api/voice'

// ── Types ─────────────────────────────────────────────────────────────────────

export type VoiceState = 'idle' | 'requesting' | 'recording' | 'error'

export interface UseVoiceInputOptions {
  /** Current query scope — forwarded to the token endpoint for dynamic keyterms. */
  documentId?: string
  bundleId?: string
  /** Multi-document scope — merged abbreviations from all selected documents. */
  documentIds?: string[]
  /** Called on each partial (interim) transcript as the user speaks. */
  onInterimTranscript: (text: string) => void
  /** Called with the full accumulated transcript when the utterance ends. */
  onFinalTranscript: (text: string) => void
  onError: (message: string) => void
}

export interface UseVoiceInputResult {
  state: VoiceState
  start: () => Promise<void>
  stop: () => void
}

// ── Deepgram WebSocket URL ────────────────────────────────────────────────────

const DG_WS_BASE = 'wss://api.deepgram.com/v1/listen'

function buildDeepgramUrl(keyterms: string[]): string {
  const params = new URLSearchParams({
    model: 'nova-3',
    language: 'en-US',
    punctuate: 'true',
    smart_format: 'true',
    interim_results: 'true',
    utterance_end_ms: '1000',
  })

  // Keyterms must be appended individually — URLSearchParams.append()
  // produces repeated &keyterm= entries which is what Deepgram expects.
  for (const term of keyterms) {
    params.append('keyterm', term)
  }

  return `${DG_WS_BASE}?${params.toString()}`
}

// ── getUserMedia error mapping ────────────────────────────────────────────────

function mapMediaError(err: unknown): string {
  if (err instanceof DOMException) {
    switch (err.name) {
      case 'NotFoundError':
      case 'DevicesNotFoundError':
        return 'No microphone found. Please connect a microphone and try again.'
      case 'NotAllowedError':
      case 'PermissionDeniedError':
        return 'Microphone access was denied. Please allow microphone access in your browser settings.'
      case 'NotReadableError':
      case 'TrackStartError':
        return 'Your microphone is in use by another application.'
      default:
        break
    }
  }
  return 'Microphone unavailable. Please check your audio settings.'
}

// ── Hook ──────────────────────────────────────────────────────────────────────

export function useVoiceInput({
  documentId,
  bundleId,
  documentIds,
  onInterimTranscript,
  onFinalTranscript,
  onError,
}: UseVoiceInputOptions): UseVoiceInputResult {
  const [state, setState] = useState<VoiceState>('idle')

  const setVoiceState = useCallback((s: VoiceState) => {
    stateRef.current = s
    setState(s)
  }, [])

  // Refs hold live resources so cleanup always operates on the current values
  // without needing them in effect dependency arrays.
  const wsRef = useRef<WebSocket | null>(null)
  const recorderRef = useRef<MediaRecorder | null>(null)
  const streamRef = useRef<MediaStream | null>(null)

  // Ref-backed state so WebSocket callbacks always see the current value
  // without going stale inside closures.
  const stateRef = useRef<VoiceState>('idle')

  // Accumulates confirmed (is_final) transcript segments across the session.
  // Multi-sentence queries arrive as several is_final events — we join them
  // so onFinalTranscript receives the complete utterance.
  const confirmedRef = useRef<string>('')

  // ── Cleanup ────────────────────────────────────────────────────────────────

  const cleanup = useCallback(() => {
    if (wsRef.current) {
      wsRef.current.onmessage = null
      wsRef.current.onclose = null
      if (wsRef.current.readyState === WebSocket.OPEN) {
        wsRef.current.close(1000, 'session ended')
      }
      wsRef.current = null
    }
    if (recorderRef.current && recorderRef.current.state !== 'inactive') {
      recorderRef.current.stop()
      recorderRef.current = null
    }
    if (streamRef.current) {
      streamRef.current.getTracks().forEach((t) => t.stop())
      streamRef.current = null
    }
    confirmedRef.current = ''
  }, [])

  // Release mic and close WebSocket on unmount.
  useEffect(() => () => cleanup(), [cleanup])

  // ── stop() ────────────────────────────────────────────────────────────────

  const stop = useCallback(() => {
    cleanup()
    setVoiceState('idle')
  }, [cleanup, setVoiceState])

  // ── start() ───────────────────────────────────────────────────────────────

  const start = useCallback(async () => {
    // Guard: MediaRecorder must be available (requires iOS 14.3+).
    if (typeof MediaRecorder === 'undefined') {
      onError('Voice input is not supported in this browser. Please update to iOS 14.3 or later.')
      setVoiceState('error')
      return
    }

    setVoiceState('requesting')
    confirmedRef.current = ''

    // 1. Request microphone access.
    let stream: MediaStream
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true, video: false })
    } catch (err) {
      onError(mapMediaError(err))
      setVoiceState('error')
      return
    }
    streamRef.current = stream

    // 2. Fetch short-lived Deepgram token + keyterms from our backend.
    let token: string
    let keyterms: string[]
    try {
      const response = await fetchVoiceToken(documentId, bundleId, documentIds)
      token = response.token
      keyterms = response.keyterms
    } catch {
      onError('Failed to start voice session. Please try again.')
      stream.getTracks().forEach((t) => t.stop())
      streamRef.current = null
      setVoiceState('error')
      return
    }

    // 3. Open WebSocket directly to Deepgram.
    // Auth is passed as a WebSocket subprotocol ('token', '<api-key>') —
    // the browser WebSocket API does not support custom headers, and Deepgram
    // requires subprotocol auth rather than the ?token= URL parameter.
    const ws = new WebSocket(buildDeepgramUrl(keyterms), ['token', token])
    wsRef.current = ws
    ws.binaryType = 'arraybuffer'

    ws.onopen = () => {
      // 4. Start MediaRecorder streaming audio chunks into the WebSocket.
      // 250ms timeslice keeps latency low while avoiding excessive messages.
      const recorder = new MediaRecorder(stream, { mimeType: bestMimeType() })
      recorderRef.current = recorder

      recorder.ondataavailable = (e) => {
        if (ws.readyState === WebSocket.OPEN && e.data.size > 0) {
          ws.send(e.data)
        }
      }

      recorder.start(250)
      setVoiceState('recording')
    }

    ws.onmessage = (event) => {
      let data: DeepgramResponse
      try {
        data = JSON.parse(event.data as string) as DeepgramResponse
      } catch {
        return
      }

      // UtteranceEnd fires after utterance_end_ms of silence — natural end
      // of the user's spoken query. Deliver the accumulated transcript and stop.
      if (data.type === 'UtteranceEnd') {
        if (confirmedRef.current) {
          onFinalTranscript(confirmedRef.current.trim())
        }
        stop()
        return
      }

      const channel = data.channel?.alternatives?.[0]
      if (!channel) return

      const transcript = channel.transcript ?? ''
      if (!transcript) return

      if (data.is_final) {
        // Confirmed segment — append to accumulator and clear interim display.
        confirmedRef.current = confirmedRef.current
          ? `${confirmedRef.current} ${transcript}`
          : transcript
        onInterimTranscript(confirmedRef.current)
      } else {
        // Partial result — show confirmed + current partial grayed out.
        const display = confirmedRef.current
          ? `${confirmedRef.current} ${transcript}`
          : transcript
        onInterimTranscript(display)
      }
    }

    ws.onerror = () => {
      onError('Voice connection error. Please try again.')
      cleanup()
      setVoiceState('error')
    }

    ws.onclose = (event) => {
      // Abnormal close (not our own 1000) — surface as an error.
      // Use stateRef (not state) to avoid a stale closure value.
      if (event.code !== 1000 && stateRef.current === 'recording') {
        onError('Voice connection closed unexpectedly. Please try again.')
        cleanup()
        setVoiceState('error')
      }
    }
  }, [documentId, bundleId, documentIds, onInterimTranscript, onFinalTranscript, onError, stop, cleanup, setVoiceState])

  return { state, start, stop }
}

// ── Helpers ───────────────────────────────────────────────────────────────────

/**
 * Pick the best supported audio MIME type for MediaRecorder.
 *
 * Safari/iOS prefers audio/mp4 (AAC); Chrome/Firefox prefer audio/webm.
 * Deepgram Nova-3 accepts both. Returning '' lets the browser pick its
 * default, which also works — but being explicit avoids codec negotiation
 * errors on some iOS versions.
 */
function bestMimeType(): string {
  const candidates = ['audio/webm;codecs=opus', 'audio/mp4', 'audio/webm', '']
  return candidates.find((m) => !m || MediaRecorder.isTypeSupported(m)) ?? ''
}

// ── Deepgram response types ───────────────────────────────────────────────────

interface DeepgramAlternative {
  transcript: string
  confidence: number
}

interface DeepgramChannel {
  alternatives: DeepgramAlternative[]
}

interface DeepgramResponse {
  type: string
  is_final?: boolean
  speech_final?: boolean
  channel?: DeepgramChannel
}
