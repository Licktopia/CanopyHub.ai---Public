"""
LLM API cost reporting CLI.

Reads the usage log produced by CostTracker and prints a structured cost
breakdown. Designed to be run as a module so the app package is importable:

    python -m app.cost.stats           # all-time summary
    python -m app.cost.stats --days 1  # today only
    python -m app.cost.stats --days 7  # last 7 days
    python -m app.cost.stats --top 10  # show 10 most expensive calls (default: 5)
    python -m app.cost.stats --log path/to/usage.jsonl  # custom log path

No external dependencies — stdlib only.
"""

import argparse
import json
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from shared.config import settings

# Import price table and alias map for savings calculations.
# These are package-internal constants; stats.py is the only non-tracker consumer.
from shared.cost.tracker import _MODEL_ALIASES, _PRICE_TABLE

_SEP = "─" * 66


# ── Record loading ──────────────────────────────────────────────────────────────

def _load_records(log_path: Path, since: datetime | None) -> list[dict[str, Any]]:
    """
    Load usage records from the JSONL log, with optional date filtering.

    Args:
        log_path: Path to usage.jsonl produced by CostTracker.
        since:    If provided, only records with timestamp >= since are returned.
                  Must be timezone-aware.

    Returns:
        List of record dicts. Missing file returns []. Malformed lines are
        silently skipped so a partially-corrupted log still produces output.
    """
    if not log_path.exists():
        return []

    records: list[dict[str, Any]] = []
    with log_path.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue

            if since is not None:
                try:
                    ts = datetime.fromisoformat(rec["timestamp"])
                    if ts.tzinfo is None:
                        ts = ts.replace(tzinfo=timezone.utc)
                    if ts < since:
                        continue
                except (KeyError, ValueError):
                    pass  # include records with unparseable timestamps

            records.append(rec)

    return records


# ── Price resolution ────────────────────────────────────────────────────────────

def _resolve_prices(model: str) -> dict[str, float] | None:
    """
    Look up the price table entry for a model string.

    Mirrors CostTracker._resolve_prices() — kept local to avoid coupling
    the stats script to CostTracker's internals beyond the shared table.
    Returns None for unknown models so savings calculations gracefully show $0.
    """
    if model in _PRICE_TABLE:
        return _PRICE_TABLE[model]
    canonical = _MODEL_ALIASES.get(model)
    if canonical and canonical in _PRICE_TABLE:
        return _PRICE_TABLE[canonical]
    for key in _PRICE_TABLE:
        if key in model or model in key:
            return _PRICE_TABLE[key]
    return None


# ── Aggregation ─────────────────────────────────────────────────────────────────

def _aggregate(records: list[dict[str, Any]], top_n: int) -> dict[str, Any]:
    """
    Compute all report statistics from a list of usage records.

    Cache savings are calculated as:
      cost_without_cache = all tokens (prompt + cache_read + cache_write)
                           charged at the standard input rate
      savings = cost_without_cache - actual cost_usd

    This shows the true net benefit: how much cheaper the run was compared to
    a hypothetical world with no caching at all.

    Args:
        records: Loaded usage record dicts.
        top_n:   How many most-expensive calls to include in the result.

    Returns:
        Dict with keys: total_calls, total_cost, by_call_type, by_model,
        cache_read_tokens, cache_write_tokens, cache_hit_rate,
        net_savings, top_calls.
    """
    total_cost = 0.0
    by_call_type: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"calls": 0, "cost": 0.0}
    )
    by_model: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"calls": 0, "cost": 0.0}
    )
    total_cache_read = 0
    total_cache_write = 0
    total_cache_write_1h = 0
    total_cache_write_5m = 0
    # For savings: only compare records where we know the price — pairing
    # cost_without_cache and actual_cost for the same records avoids spurious
    # negative savings when an unknown-model record has cost_usd > 0.
    total_cost_without_cache = 0.0
    total_cost_for_savings = 0.0

    for rec in records:
        cost = float(rec.get("cost_usd", 0.0))
        ct = rec.get("call_type", "unknown")
        model = rec.get("model", "unknown")
        pt = int(rec.get("prompt_tokens", 0) or 0)
        ot = int(rec.get("completion_tokens", 0) or 0)
        cr = int(rec.get("cache_read_tokens", 0) or 0)
        # Support both new split fields and legacy single field.
        cw_1h = int(rec.get("cache_write_1h_tokens", 0) or 0)
        cw_5m = int(rec.get("cache_write_5m_tokens", 0) or 0)
        cw_legacy = int(rec.get("cache_write_tokens", 0) or 0)
        cw = cw_1h + cw_5m if (cw_1h or cw_5m) else cw_legacy

        total_cost += cost
        by_call_type[ct]["calls"] += 1
        by_call_type[ct]["cost"] += cost
        by_model[model]["calls"] += 1
        by_model[model]["cost"] += cost
        total_cache_read += cr
        total_cache_write += cw
        total_cache_write_1h += cw_1h
        total_cache_write_5m += cw_5m

        # Hypothetical cost if every token were charged at the standard input rate.
        # Only computed for known models — unknown-model records are excluded from
        # both sides of the savings calculation so they don't skew the result.
        prices = _resolve_prices(model)
        if prices:
            cost_without_cache = (
                (pt + cr + cw) / 1_000_000 * prices["input"]
                + ot / 1_000_000 * prices["output"]
            )
            total_cost_without_cache += cost_without_cache
            total_cost_for_savings += cost

    net_savings = total_cost_without_cache - total_cost_for_savings

    total_cache_tokens = total_cache_read + total_cache_write
    cache_hit_rate = (
        total_cache_read / total_cache_tokens if total_cache_tokens > 0 else 0.0
    )

    top_calls = sorted(
        records, key=lambda r: float(r.get("cost_usd", 0.0)), reverse=True
    )[:top_n]

    return {
        "total_calls": len(records),
        "total_cost": total_cost,
        "by_call_type": dict(by_call_type),
        "by_model": dict(by_model),
        "cache_read_tokens": total_cache_read,
        "cache_write_tokens": total_cache_write,
        "cache_write_1h_tokens": total_cache_write_1h,
        "cache_write_5m_tokens": total_cache_write_5m,
        "cache_hit_rate": cache_hit_rate,
        "net_savings": net_savings,
        "top_calls": top_calls,
    }


# ── Formatting ──────────────────────────────────────────────────────────────────

def _fmt_cost(usd: float) -> str:
    return f"${usd:.6f}"


def _print_report(
    stats: dict[str, Any], period_label: str, top_n: int, log_path: Path
) -> None:
    """Print the cost report to stdout."""
    print(_SEP)
    print(
        f"  LLM Cost Report  ·  {period_label}  ·  "
        f"{stats['total_calls']:,} calls"
    )
    print(_SEP)
    print(f"\n  Total cost:    {_fmt_cost(stats['total_cost'])}")
    print(f"  Log file:      {log_path}\n")

    # ── By call type ──────────────────────────────────────────────────────────
    print("  By call type:")
    ct_rows = sorted(
        stats["by_call_type"].items(), key=lambda x: -x[1]["cost"]
    )
    ct_w = max((len(k) for k in stats["by_call_type"]), default=10)
    for name, d in ct_rows:
        avg = d["cost"] / d["calls"] if d["calls"] else 0.0
        print(
            f"    {name:<{ct_w}}  {d['calls']:>5} calls  "
            f"{_fmt_cost(d['cost'])}  avg {_fmt_cost(avg)}"
        )

    # ── By model ──────────────────────────────────────────────────────────────
    print("\n  By model:")
    model_rows = sorted(
        stats["by_model"].items(), key=lambda x: -x[1]["cost"]
    )
    m_w = max((len(k) for k in stats["by_model"]), default=10)
    for name, d in model_rows:
        print(
            f"    {name:<{m_w}}  {d['calls']:>5} calls  "
            f"{_fmt_cost(d['cost'])}"
        )

    # ── Cache performance ─────────────────────────────────────────────────────
    print("\n  Cache performance:")
    cr = stats["cache_read_tokens"]
    cw = stats["cache_write_tokens"]
    cw_1h = stats["cache_write_1h_tokens"]
    cw_5m = stats["cache_write_5m_tokens"]
    if cr == 0 and cw == 0:
        print("    No cached tokens recorded yet.")
    else:
        rate_pct = stats["cache_hit_rate"] * 100
        if cw_1h or cw_5m:
            print(f"    Cache write 1h tokens:     {cw_1h:>12,}  (system prompt, tools)")
            print(f"    Cache write 5m tokens:     {cw_5m:>12,}  (tool results)")
        else:
            # Legacy records: no TTL split available
            print(f"    Cache write tokens:        {cw:>12,}")
        print(f"    Cache read tokens:         {cr:>12,}")
        print(
            f"    Hit rate:                  {rate_pct:>11.1f}%"
            f"  (reads / (reads + writes))"
        )
        print(
            f"    Net savings vs no cache:   "
            f"{_fmt_cost(stats['net_savings'])}"
        )

    # ── Top N calls ───────────────────────────────────────────────────────────
    print(f"\n  Top {top_n} most expensive calls:")
    for i, rec in enumerate(stats["top_calls"], 1):
        ts = (rec.get("timestamp") or "")[:19].replace("T", " ")
        ct = rec.get("call_type", "?")
        cost = float(rec.get("cost_usd", 0.0))
        preview = rec.get("query_preview") or "[ingestion]"
        if len(preview) > 48:
            preview = preview[:45] + "..."
        print(f"    {i}.  {_fmt_cost(cost)}  {ct:<20}  {ts}  {preview!r}")

    print(f"\n{_SEP}")


# ── Entry point ─────────────────────────────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser(
        description="Report LLM API cost from the usage log.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  python -m app.cost.stats           # all-time summary\n"
            "  python -m app.cost.stats --days 1  # today only\n"
            "  python -m app.cost.stats --days 7  # last 7 days\n"
            "  python -m app.cost.stats --top 10  # show 10 most expensive calls\n"
        ),
    )
    parser.add_argument(
        "--days", type=int, default=None, metavar="N",
        help="Only include records from the last N days. Omit for all-time.",
    )
    parser.add_argument(
        "--top", type=int, default=5, metavar="N",
        help="Number of most expensive calls to show (default: 5).",
    )
    parser.add_argument(
        "--log", type=str, default=None, metavar="PATH",
        help="Path to usage.jsonl (default: settings.cost_log_path).",
    )
    args = parser.parse_args()

    log_path = Path(args.log) if args.log else Path(settings.cost_log_path)

    if args.days is not None:
        since: datetime | None = datetime.now(timezone.utc) - timedelta(days=args.days)
        period_label = f"last {args.days} day{'s' if args.days != 1 else ''}"
    else:
        since = None
        period_label = "all time"

    records = _load_records(log_path, since)

    if not records:
        if not log_path.exists():
            print(
                f"No usage log found at {log_path}.\n"
                "Start making API calls to generate one."
            )
        else:
            print(f"No records found for period: {period_label}.")
        return

    stats = _aggregate(records, top_n=args.top)
    _print_report(stats, period_label, top_n=args.top, log_path=log_path)


if __name__ == "__main__":
    main()
