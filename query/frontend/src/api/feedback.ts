/**
 * Feedback API — POST /api/feedback.
 *
 * Fire-and-forget from the UI: called when the lawyer clicks thumbs up/down
 * or flags a selected passage as the answer. Errors are swallowed so a
 * failed feedback submission never disrupts the lawyer's workflow.
 */
import type { FeedbackRequest } from '@/types/api'
import client from './client'

export async function submitFeedback(request: FeedbackRequest): Promise<void> {
  await client.post('/feedback', request)
}
