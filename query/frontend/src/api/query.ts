/**
 * Non-streaming query API call (fallback / testing).
 * Mirrors POST /api/query (without ?stream=true).
 */
import type { QueryRequest, QueryResponse } from '@/types/api'
import client from './client'

export async function queryDocuments(request: QueryRequest): Promise<QueryResponse> {
  const res = await client.post<QueryResponse>('/query', request, {
    // LLM calls can take 30-60 seconds
    timeout: 120_000,
  })
  return res.data
}
