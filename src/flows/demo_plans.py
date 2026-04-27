"""Deprecated: plan definitions now live in src/flows/plans/ and plan_registry."""

from .agent import choose_agent
from .plan_registry import get_plan, list_plan_ids, plan_title

__all__ = ["choose_agent", "get_plan", "list_plan_ids", "plan_title"]
