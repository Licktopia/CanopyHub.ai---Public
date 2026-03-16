/**
 * Modal shown when the user tries to start a new conversation but has already
 * hit the account conversation limit (API returns 409).
 *
 * The user must delete an existing conversation from the Chats list before
 * they can create a new one.
 */

interface ConversationLimitModalProps {
  limit: number
  onDismiss: () => void
}

export function ConversationLimitModal({ limit, onDismiss }: ConversationLimitModalProps) {
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4">
      {/* Backdrop */}
      <div className="absolute inset-0 bg-black/40" onClick={onDismiss} />

      <div className="relative z-10 w-full max-w-sm rounded-2xl bg-white p-6 shadow-xl">
        <div className="mb-3 flex items-center gap-3">
          <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-amber-100">
            <svg className="h-5 w-5 text-amber-600" fill="none" viewBox="0 0 24 24" stroke="currentColor">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M12 9v2m0 4h.01M10.29 3.86L1.82 18a2 2 0 001.71 3h16.94a2 2 0 001.71-3L13.71 3.86a2 2 0 00-3.42 0z" />
            </svg>
          </div>
          <h2 className="text-sm font-semibold text-slate-800">Conversation limit reached</h2>
        </div>

        <p className="mb-5 text-sm text-slate-600 leading-relaxed">
          You have {limit} / {limit} conversations saved. Delete one from the{' '}
          <strong className="font-medium">Chats</strong> list to start a new one.
        </p>

        <button
          onClick={onDismiss}
          className="w-full rounded-lg bg-[#6B7A2A] px-4 py-2 text-sm font-medium text-white hover:bg-[#5a6622] transition-colors"
        >
          Got it
        </button>
      </div>
    </div>
  )
}
