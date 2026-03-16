/**
 * API client functions for the conversations endpoints.
 *
 * All functions use the shared axios client which attaches the Cognito JWT
 * and X-Account-Id header on every request.
 */
import client from './client'
import type { ConversationDetail, ConversationListResponse, SourceChunk } from '@/types/api'

export async function listConversations(): Promise<ConversationListResponse> {
  const res = await client.get<ConversationListResponse>('/conversations')
  return res.data
}

export async function createConversation(
  title: string,
  bundleId: string | null,
): Promise<string> {
  const res = await client.post<{ conversation_id: string }>('/conversations', {
    title,
    bundle_id: bundleId,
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
  quality_tier?: string | null
  model?: string | null
  is_agent_mode?: boolean
}

export async function appendMessage(
  conversationId: string,
  payload: AppendMessagePayload,
): Promise<void> {
  await client.post(`/conversations/${conversationId}/messages`, {
    query: payload.query,
    answer: payload.answer,
    sources: payload.sources ?? [],
    quality_tier: payload.quality_tier ?? null,
    model: payload.model ?? null,
    is_agent_mode: payload.is_agent_mode ?? true,
  })
}

export async function generateConversationTitle(conversationId: string): Promise<string> {
  const res = await client.post<{ title: string }>(`/conversations/${conversationId}/title`)
  return res.data.title
}
