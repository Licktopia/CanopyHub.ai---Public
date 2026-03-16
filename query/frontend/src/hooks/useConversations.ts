/**
 * Hook for managing the conversation list (sidebar state).
 *
 * Handles fetching, deleting, and renaming conversations.
 * Optimistically updates local state on delete/rename so the UI
 * feels instant while the API call completes in the background.
 */
import { useState, useCallback } from 'react'
import type { ConversationSummary } from '@/types/api'
import {
  listConversations,
  deleteConversation as apiDelete,
  renameConversation as apiRename,
} from '@/api/conversations'

export interface UseConversations {
  conversations: ConversationSummary[]
  total: number
  limit: number
  isLoading: boolean
  fetchConversations: () => Promise<void>
  deleteConversation: (id: string) => Promise<void>
  renameConversation: (id: string, title: string) => Promise<void>
}

export function useConversations(): UseConversations {
  const [conversations, setConversations] = useState<ConversationSummary[]>([])
  const [total, setTotal] = useState(0)
  const [limit, setLimit] = useState(25)
  const [isLoading, setIsLoading] = useState(false)

  const fetchConversations = useCallback(async () => {
    setIsLoading(true)
    try {
      const data = await listConversations()
      setConversations(data.conversations)
      setTotal(data.total)
      setLimit(data.limit)
    } catch {
      // Silently fail — sidebar just won't show conversations.
    } finally {
      setIsLoading(false)
    }
  }, [])

  const deleteConversation = useCallback(async (id: string) => {
    // Optimistic update — remove from list immediately.
    setConversations((prev) => prev.filter((c) => c.conversation_id !== id))
    setTotal((prev) => Math.max(0, prev - 1))
    await apiDelete(id)
  }, [])

  const renameConversation = useCallback(async (id: string, title: string) => {
    // Optimistic update — show new title immediately.
    setConversations((prev) =>
      prev.map((c) => (c.conversation_id === id ? { ...c, title } : c)),
    )
    await apiRename(id, title)
  }, [])

  return {
    conversations,
    total,
    limit,
    isLoading,
    fetchConversations,
    deleteConversation,
    renameConversation,
  }
}
