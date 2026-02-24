/**
 * A single message in the conversation thread.
 *
 * User turns: plain query text + optional template label
 * Assistant turns: streamed markdown answer + source panel + error state
 *
 * react-markdown renders the answer with basic typography styles applied
 * via inline className props (no external CSS required).
 */
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import type { Message } from '@/hooks/useConversation'
import { SourcePanel } from '@/components/sources/SourcePanel'
import { StreamingIndicator } from './StreamingIndicator'

interface MessageBubbleProps {
  message: Message
}

const TEMPLATE_LABELS: Record<string, string> = {
  four_factor_analysis: 'Four-Factor Analysis',
  bart_determination: 'BART Determination',
  reasonable_progress: 'Reasonable Progress',
  facility_overview: 'Facility Overview',
  epa_proposal: 'EPA Proposal',
  response_to_comments: 'Response to Comments',
}

export function MessageBubble({ message }: MessageBubbleProps) {
  if (message.role === 'user') {
    return (
      <div className="flex justify-end">
        <div className="max-w-[75%]">
          {message.templateKey && (
            <p className="mb-1 text-right text-xs text-slate-400">
              Template: {TEMPLATE_LABELS[message.templateKey] ?? message.templateKey}
            </p>
          )}
          <div className="rounded-2xl bg-blue-600 px-4 py-2.5 text-sm text-white">
            {message.query}
          </div>
        </div>
      </div>
    )
  }

  // Assistant message
  return (
    <div className="flex justify-start">
      <div className="max-w-[85%] w-full">
        <div className="rounded-2xl bg-white px-4 py-3 shadow-sm ring-1 ring-slate-200">
          {message.error ? (
            <p className="text-sm text-red-600">{message.error}</p>
          ) : (
            <>
              {message.answer ? (
                <div className="prose prose-sm max-w-none text-slate-800
                  [&_p]:my-1 [&_ul]:my-1 [&_ol]:my-1 [&_li]:my-0.5
                  [&_h1]:text-base [&_h2]:text-sm [&_h3]:text-sm
                  [&_strong]:font-semibold [&_code]:bg-slate-100 [&_code]:px-1 [&_code]:rounded
                  [&_blockquote]:border-l-2 [&_blockquote]:border-slate-300 [&_blockquote]:pl-3 [&_blockquote]:text-slate-600">
                  <ReactMarkdown remarkPlugins={[remarkGfm]}>
                    {message.answer}
                  </ReactMarkdown>
                </div>
              ) : message.isStreaming ? null : (
                <p className="text-sm text-slate-400">No response.</p>
              )}
              {message.isStreaming && (message.answer === '' || !message.answer) && (
                <StreamingIndicator />
              )}
            </>
          )}
        </div>

        {/* Sources shown below the answer card */}
        {(message.sources?.length ?? 0) > 0 && (
          <SourcePanel sources={message.sources!} />
        )}
      </div>
    </div>
  )
}
