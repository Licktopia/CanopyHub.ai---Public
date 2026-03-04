"""
Cost tracking module for LLM API calls.

Provides a module-level CostTracker singleton that records token usage and
cost to a JSONL log file. Import cost_tracker anywhere to record usage:

    from packages.shared.cost import cost_tracker
    cost_tracker.record(response.usage, model="anthropic/claude-sonnet-4-6", call_type="query")

See tracker.py for the full CostTracker API and UsageRecord schema.
"""

from packages.shared.cost.tracker import CostTracker, UsageRecord, cost_tracker

__all__ = ["CostTracker", "UsageRecord", "cost_tracker"]
