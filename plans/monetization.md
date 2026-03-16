# Monetization — Basic vs Pro

> Early-stage thinking. Not yet implemented. Keep in mind when designing
> features — avoid hardcoding limits or feature flags that would be hard
> to retrofit.

## Plan Tiers

| Feature | Basic (free) | Pro |
|---------|-------------|-----|
| Conversations | 5 | 100 |
| Quality tiers | Focused, Quick | Deep, Analytical, Focused, Quick |
| Voice input | No | Yes |
| Export (PDF, Word) | No | Yes |
| Save to device (JSON) | No | Yes |
| Import from device | No | Yes |
| AI summary generation | No | Yes |
| `[···]` action menu | Rename, Delete | Rename, Generate summary, Export, Save to device, Delete |

## Notes

- Basic users hitting 5-conversation limit must delete one before creating
  a new one. No save/export path — the limit is the nudge to upgrade.
- JSON export is gated (not a free "backup" mechanism) — it's part of the
  pro value proposition alongside PDF/Word.
- Import is gated alongside export — no point importing if you can't save.
- Deep + Analytical tiers are pro-only. These are the high-cost research
  modes that produce the most thorough answers — a natural pro differentiator.
- Voice input is a convenience feature that adds cost (Deepgram API) — pro only.
- Summary generation costs fractions of a cent per call (Haiku) but it's a
  quality-of-life feature that makes the tool feel more powerful — pro only.

## Implementation Approach (when ready)

- Add `plan` column to `accounts` table (`basic` | `pro`, default `basic`)
- Enforce conversation limit from `plan` at create time in `ConversationService`
- Gate feature flags via `/api/config` endpoint (already returns feature flags
  to the frontend) — add `plan` to the response so the frontend can show/hide
  pro-only UI elements
- The `[···]` action menu, export dialog, voice button, tier selector, and
  summary button all conditionally render based on `plan`
- Consider a `SHOW_UPGRADE_PROMPT` env var for controlling whether the upgrade
  nudge UI is shown (useful for self-hosted deployments where there's no
  upgrade path)

## Open Questions

- What is the upgrade path? In-app payment (Stripe), manual provisioning,
  or something else?
- Do law firms buy per-seat or per-account?
- Is there a trial period on pro features?
- Should document manager accounts (ingestion access) always be pro?
