/**
 * Main content area: conversation thread (top) + query bar (bottom).
 * A vertical Group lets the user drag the handle to resize both panels.
 */
import { useState } from 'react'
import { Group, Panel, Separator } from 'react-resizable-panels'
import type { BundleRecord, DocumentRecord, QueryScope } from '@/types/api'
import type { Message } from '@/hooks/useConversation'
import type { TemplateDefinition } from '@/hooks/useTemplates'
import { ConversationThread } from '@/components/conversation/ConversationThread'
import { QueryBar } from '@/components/query/QueryBar'

interface MainAreaProps {
  messages: Message[]
  documents: DocumentRecord[]
  bundles: BundleRecord[]
  templates: TemplateDefinition[]
  isQuerying: boolean
  isIngesting: boolean
  scope: QueryScope | null
  onScopeChange: (scope: QueryScope | null) => void
  onSend: (
    query: string,
    templateKey?: string,
    templateParams?: Record<string, string>,
    documentId?: string | null,
    bundleId?: string | null,
    agentMode?: boolean,
  ) => void
  onStop: () => void
  onClear: () => void
}

export function MainArea({
  messages,
  documents,
  bundles,
  templates,
  isQuerying,
  isIngesting,
  scope,
  onScopeChange,
  onSend,
  onStop,
  onClear,
}: MainAreaProps) {
  const [agentMode, setAgentMode] = useState(false)

  return (
    <Group orientation="vertical" className="h-full">

      <Panel minSize="100px" className="flex flex-col overflow-hidden">
        <ConversationThread messages={messages} onClear={onClear} />
      </Panel>

      <Separator className="h-1.5 cursor-row-resize bg-slate-200 transition-colors hover:bg-blue-400" />

      <Panel defaultSize="28%" minSize="80px" maxSize="70%" className="flex flex-col">
        <QueryBar
          documents={documents}
          bundles={bundles}
          templates={templates}
          scope={scope}
          onScopeChange={onScopeChange}
          onSend={onSend}
          onStop={onStop}
          isQuerying={isQuerying}
          isIngesting={isIngesting}
          agentMode={agentMode}
          onAgentModeChange={setAgentMode}
        />
      </Panel>

    </Group>
  )
}
