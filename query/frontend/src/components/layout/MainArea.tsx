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
    templateKey?: string,
    templateParams?: Record<string, string>,
    documentId?: string | null,
    bundleId?: string | null,
    agentMode?: boolean,
    documentIds?: string[] | null,
    mentionedDocumentIds?: string[] | null,
  ) => void
  onStop: () => void
  onClear: () => void
  voiceEnabled?: boolean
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
  onClear,
  voiceEnabled = false,
}: MainAreaProps) {
  return (
    <Group orientation="vertical" className="h-full">

      <Panel minSize="100px" className="flex flex-col overflow-hidden">
        <ConversationThread messages={messages} onClear={onClear} />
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
        />
      </Panel>

    </Group>
  )
}
