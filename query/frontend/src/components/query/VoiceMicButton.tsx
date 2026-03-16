/**
 * VoiceMicButton — microphone toggle for voice query input.
 *
 * Sits in the button column of QueryBar, above the send/stop button.
 * Visual state reflects the current VoiceState from useVoiceInput:
 *
 *   idle       — slate mic icon, same style as other toolbar buttons
 *   requesting — spinner while fetching token + opening WebSocket
 *   recording  — red mic with pulsing ring animation
 *   error      — amber mic-slash with tooltip showing the error message
 *
 * Hidden entirely when voiceEnabled is false — no layout shift.
 */
import type { VoiceState } from '@/hooks/useVoiceInput'

interface VoiceMicButtonProps {
  state: VoiceState
  onStart: () => void
  onStop: () => void
  errorMessage?: string
  /** Disable while a query is in flight so mic can't start mid-response. */
  disabled?: boolean
}

export function VoiceMicButton({
  state,
  onStart,
  onStop,
  errorMessage,
  disabled = false,
}: VoiceMicButtonProps) {
  const isRecording = state === 'recording'
  const isRequesting = state === 'requesting'
  const isError = state === 'error'

  function handleClick() {
    if (isRecording) {
      onStop()
    } else if (state === 'idle' || isError) {
      onStart()
    }
  }

  return (
    <button
      type="button"
      onClick={handleClick}
      disabled={disabled || isRequesting}
      title={
        isError
          ? (errorMessage ?? 'Voice input error — click to retry')
          : isRecording
            ? 'Stop recording'
            : 'Start voice input'
      }
      className={`relative flex h-8 w-10 items-center justify-center rounded-md transition-colors
        disabled:cursor-not-allowed disabled:opacity-40
        ${isRecording
          ? 'bg-red-500 text-white hover:bg-red-600'
          : isError
            ? 'text-amber-500 hover:bg-amber-50'
            : 'text-slate-400 hover:bg-slate-100 hover:text-slate-600'
        }`}
    >
      {/* Pulsing ring while recording */}
      {isRecording && (
        <span className="absolute inset-0 animate-ping rounded-md bg-red-400 opacity-50" />
      )}

      {isRequesting ? (
        /* Spinner */
        <svg
          className="h-5 w-5 animate-spin"
          xmlns="http://www.w3.org/2000/svg"
          fill="none"
          viewBox="0 0 24 24"
          aria-hidden="true"
        >
          <circle className="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="4" />
          <path
            className="opacity-75"
            fill="currentColor"
            d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4z"
          />
        </svg>
      ) : isError ? (
        /* Mic-slash icon */
        <svg
          className="relative h-5 w-5"
          xmlns="http://www.w3.org/2000/svg"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          strokeWidth="2"
          strokeLinecap="round"
          strokeLinejoin="round"
          aria-hidden="true"
        >
          <line x1="2" y1="2" x2="22" y2="22" />
          <path d="M18.89 13.23A7.12 7.12 0 0019 12v-2" />
          <path d="M5 10v2a7 7 0 0012 4.9" />
          <path d="M8 8V6a4 4 0 018 0v4" />
          <path d="M12 19v3" />
          <path d="M8 23h8" />
          <rect x="8" y="2" width="8" height="11" rx="2" />
        </svg>
      ) : (
        /* Mic icon (idle + recording) */
        <svg
          className="relative h-5 w-5"
          xmlns="http://www.w3.org/2000/svg"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          strokeWidth="2"
          strokeLinecap="round"
          strokeLinejoin="round"
          aria-hidden="true"
        >
          <rect x="9" y="2" width="6" height="11" rx="3" />
          <path d="M5 10v2a7 7 0 0014 0v-2" />
          <path d="M12 19v3" />
          <path d="M8 23h8" />
        </svg>
      )}
    </button>
  )
}
