/**
 * Main content area: conversation thread (top) + query bar (bottom).
 * A vertical Group lets the user drag the handle to resize both panels.
 */
import { Group, Panel, Separator } from 'react-resizable-panels'
import type { BundleRecord, DocumentRecord, QueryScope } from '@/types/api'
import type { Message } from '@/hooks/useConversation'
import { ConversationThread } from '@/components/conversation/ConversationThread'
import { QueryBar } from '@/components/query/QueryBar'

interface MainAreaProps {
  messages: Message[]
  documents: DocumentRecord[]
  bundles: BundleRecord[]
  isQuerying: boolean
  scope: QueryScope | null
  onScopeChange: (scope: QueryScope | null) => void
  onSend: (
    query: string,
    documentId?: string | null,
    bundleId?: string | null,
    agentMode?: boolean,
    documentIds?: string[] | null,
    mentionedDocumentIds?: string[] | null,
  ) => void
  onStop: () => void
  onNew: () => void
  conversationTitle?: string | null
  bundleTitle?: string | null
  /** ISO-8601 UTC. Set when the active conversation's bundle will be deleted soon. */
  bundleExpiresAt?: string | null
  /** bundle_id of the active conversation. null means bundle was deleted (read-only). */
  activeConversationBundleId?: string | null
  /** Archived bundle fetched on-demand when the conversation references it. */
  activeArchivedBundle?: BundleRecord | null
  voiceEnabled?: boolean
  hasWorkingGroup?: boolean
  onContinueResearching?: (messageId: string) => void
  onDismissContinuation?: (messageId: string) => void
  onSynthesizeNow?: (messageId: string) => void
  onContinueFromChoice?: (messageId: string) => void
}

export function MainArea({
  messages,
  documents,
  bundles,
  isQuerying,
  scope,
  onScopeChange,
  onSend,
  onStop,
  onNew,
  conversationTitle,
  bundleTitle,
  bundleExpiresAt,
  activeConversationBundleId,
  activeArchivedBundle,
  voiceEnabled = false,
  hasWorkingGroup,
  onContinueResearching,
  onDismissContinuation,
  onSynthesizeNow,
  onContinueFromChoice,
}: MainAreaProps) {
  // The conversation is read-only when there are messages but no scope is available —
  // meaning the source documents (bundle or individual docs) have been deleted.
  // Using scope === null (not activeConversationBundleId === null) is critical:
  // document-scoped conversations also have bundle_id = null in the DB, so the
  // old check would incorrectly disable the textarea for those conversations.
  // Archived-bundle conversations are NOT read-only — documents still exist.
  const isReadOnly = messages.length > 0 && scope === null && !activeArchivedBundle

  return (
    <Group orientation="vertical" className="h-full">

      <Panel minSize="100px" className="flex flex-col overflow-hidden">
        <ConversationThread
          messages={messages}
          onNew={onNew}
          conversationTitle={conversationTitle}
          bundleTitle={bundleTitle}
          bundleExpiresAt={bundleExpiresAt}
          activeConversationBundleId={activeConversationBundleId}
          activeArchivedBundle={activeArchivedBundle}
          isReadOnly={isReadOnly}
          onContinueResearching={onContinueResearching}
          onDismissContinuation={onDismissContinuation}
          onSynthesizeNow={onSynthesizeNow}
          onContinueFromChoice={onContinueFromChoice}
        />
      </Panel>

      <Separator className="h-1.5 cursor-row-resize bg-slate-200 transition-colors hover:bg-[#6B7A2A]" />

      <Panel defaultSize="28%" minSize="80px" maxSize="70%" className="flex flex-col">
        <QueryBar
          documents={documents}
          bundles={bundles}
          scope={scope}
          onScopeChange={onScopeChange}
          onSend={onSend}
          onStop={onStop}
          isQuerying={isQuerying}
          mobile={false}
          voiceEnabled={voiceEnabled}
          hasWorkingGroup={hasWorkingGroup}
          activeArchivedBundle={activeArchivedBundle}
          disabled={isReadOnly}
        />
      </Panel>

    </Group>
  )
}
