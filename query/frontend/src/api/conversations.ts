/**
 * API client functions for the conversations endpoints.
 *
 * All functions use the shared axios client which attaches the Cognito JWT
 * and X-Account-Id header on every request.
 */
import client from './client'
import type { ConversationDetail, ConversationListResponse, SourceChunk, UsageInfo } from '@/types/api'

export async function listConversations(): Promise<ConversationListResponse> {
  const res = await client.get<ConversationListResponse>('/conversations')
  return res.data
}

export async function createConversation(
  title: string,
  bundleId: string | null,
  documentIds: string[] | null = null,
  parentBundleId: string | null = null,
): Promise<string> {
  const res = await client.post<{ conversation_id: string }>('/conversations', {
    title,
    bundle_id: bundleId,
    document_ids: documentIds,
    parent_bundle_id: parentBundleId,
  })
  return res.data.conversation_id
}

export async function getConversation(id: string): Promise<ConversationDetail> {
  const res = await client.get<ConversationDetail>(`/conversations/${id}`)
  return res.data
}

export async function renameConversation(id: string, title: string): Promise<void> {
  await client.patch(`/conversations/${id}`, { title })
}

export async function deleteConversation(id: string): Promise<void> {
  await client.delete(`/conversations/${id}`)
}

export interface AppendMessagePayload {
  query: string
  answer: string
  sources?: SourceChunk[]
  all_sources?: SourceChunk[] | null
  quality_tier?: string | null
  model?: string | null
  is_agent_mode?: boolean
  tool_steps?: Record<string, unknown>[] | null
  usage?: UsageInfo | null
  warning?: string | null
}

/** Returns the server-assigned message_id for the new row. */
export async function appendMessage(
  conversationId: string,
  payload: AppendMessagePayload,
): Promise<string> {
  const res = await client.post<{ message_id: string }>(`/conversations/${conversationId}/messages`, {
    query: payload.query,
    answer: payload.answer,
    sources: payload.sources ?? [],
    all_sources: payload.all_sources ?? null,
    quality_tier: payload.quality_tier ?? null,
    model: payload.model ?? null,
    is_agent_mode: payload.is_agent_mode ?? true,
    tool_steps: payload.tool_steps ?? null,
    usage: payload.usage ?? null,
    warning: payload.warning ?? null,
  })
  return res.data.message_id
}

/** Update an existing message turn (e.g. after continuation). */
export async function updateMessage(
  conversationId: string,
  messageId: string,
  payload: Omit<AppendMessagePayload, 'query' | 'is_agent_mode'>,
): Promise<void> {
  await client.put(`/conversations/${conversationId}/messages/${messageId}`, {
    answer: payload.answer,
    sources: payload.sources ?? null,
    all_sources: payload.all_sources ?? null,
    quality_tier: payload.quality_tier ?? null,
    model: payload.model ?? null,
    tool_steps: payload.tool_steps ?? null,
    usage: payload.usage ?? null,
    warning: payload.warning ?? null,
  })
}

export async function generateConversationTitle(conversationId: string): Promise<string> {
  const res = await client.post<{ title: string }>(`/conversations/${conversationId}/title`)
  return res.data.title
}

export async function generateSummary(conversationId: string): Promise<{ summary: string; summary_generated_at: string }> {
  const res = await client.post(`/conversations/${conversationId}/summary`)
  return res.data
}

export async function updateSummary(conversationId: string, summary: string): Promise<{ summary: string; summary_generated_at: string }> {
  const res = await client.patch(`/conversations/${conversationId}/summary`, { summary })
  return res.data
}

/**
 * Download a conversation as a file.
 *
 * Fetches the export via the authenticated axios client (so the JWT is
 * included) then triggers a browser file download from the blob.
 */
export async function downloadConversation(
  conversationId: string,
  format: 'json' | 'pdf' | 'docx',
  includeSummary: boolean,
): Promise<void> {
  const params = new URLSearchParams({ format })
  if (includeSummary) params.set('include_summary', 'true')

  const res = await client.get(`/conversations/${conversationId}/export?${params}`, {
    responseType: 'blob',
  })

  const ext = format === 'docx' ? 'docx' : format === 'pdf' ? 'pdf' : 'json'
  const filename = `conversation-${conversationId.slice(0, 8)}.${ext}`

  const url = URL.createObjectURL(res.data as Blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  a.click()
  URL.revokeObjectURL(url)
}

/**
 * Update the active document subset for a conversation.
 *
 * Keeps document_ids in sync with the frontend scope state (rule 3 of the
 * scope-tracking contract). Fires whenever the user changes scope while a
 * conversation is active. document_ids=null resets to full-bundle scope.
 */
export async function patchConversationScope(
  conversationId: string,
  documentIds: string[] | null,
): Promise<void> {
  await client.patch(`/conversations/${conversationId}/scope`, { document_ids: documentIds })
}

/** Import a conversation from a JSON export file. Returns the new conversation_id. */
export async function importConversation(data: Record<string, unknown>): Promise<string> {
  const res = await client.post<{ conversation_id: string }>('/conversations/import', data)
  return res.data.conversation_id
}
