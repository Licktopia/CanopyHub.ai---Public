/**
 * Animated dots shown while the LLM is generating a response.
 */
export function StreamingIndicator() {
  return (
    <span className="inline-flex items-center gap-0.5 py-1">
      {[0, 1, 2].map((i) => (
        <span
          key={i}
          className="inline-block h-1.5 w-1.5 animate-bounce rounded-full bg-slate-400"
          style={{ animationDelay: `${i * 150}ms` }}
        />
      ))}
    </span>
  )
}
