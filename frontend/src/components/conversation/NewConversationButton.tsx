/**
 * Clears the conversation thread and resets all query state.
 */
interface NewConversationButtonProps {
  onClick: () => void
  disabled?: boolean
}

export function NewConversationButton({ onClick, disabled }: NewConversationButtonProps) {
  return (
    <button
      onClick={onClick}
      disabled={disabled}
      className="flex w-full items-center gap-2 rounded-lg px-3 py-2 text-sm font-medium text-slate-600 hover:bg-slate-100 disabled:opacity-50"
    >
      <svg className="h-4 w-4" fill="none" viewBox="0 0 24 24" stroke="currentColor">
        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.5} d="M12 4v16m8-8H4" />
      </svg>
      New Conversation
    </button>
  )
}
