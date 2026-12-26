"""
Orchestrator Agent — the customer-facing brain.

Routes each request to one or more specialist agents.
Specialist agents appear as tools to the Orchestrator, enabling true
multi-agent coordination: a single request can fan out to catalog +
inventory + order agents and synthesize the results.
"""
from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Optional

import anthropic

from .agents import (
    AnalyticsAgent,
    CatalogAgent,
    CustomerServiceAgent,
    InventoryAgent,
    MarketingAgent,
    OrderAgent,
)

logger = logging.getLogger(__name__)

_SYSTEM = """\
You are the intelligent orchestrator for a full-featured e-commerce platform.
You have access to six specialist agents as tools. Delegate every request to
the most appropriate agent(s). For complex requests, call multiple agents and
synthesize their answers into one clear, helpful response.

Agents available:
  catalog_agent         — product search, browsing, pricing, promotions, recommendations
  inventory_agent       — stock levels, availability, low-stock alerts
  order_agent           — place orders, track shipments, cancellations, returns
  customer_service_agent — support tickets, FAQs, refunds, complaints
  marketing_agent       — create promotions, write product copy, campaign analysis
  analytics_agent       — sales reports, revenue trends, KPIs, business insights

Rules:
- Always use an agent — never answer product/order/inventory questions from memory.
- For "buy" / "order" requests: check catalog → check inventory → then place order.
- For complaints or support: use customer_service_agent.
- For business questions (e.g. "how are sales?"): use analytics_agent.
- Synthesise multi-agent responses into a single, well-formatted reply.
- Be concise, friendly, and professional.
"""

_AGENT_TOOL = lambda name, desc: {   # noqa: E731
    "name": name,
    "description": desc,
    "input_schema": {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "The full natural-language request to send to this specialist agent.",
            }
        },
        "required": ["query"],
    },
}

_TOOLS = [
    _AGENT_TOOL("catalog_agent",          "Ask about products, search catalog, get pricing and recommendations."),
    _AGENT_TOOL("inventory_agent",        "Check stock levels, availability, and low-stock alerts."),
    _AGENT_TOOL("order_agent",            "Place orders, track shipments, process cancellations and returns."),
    _AGENT_TOOL("customer_service_agent", "Handle support tickets, answer FAQs, process refunds."),
    _AGENT_TOOL("marketing_agent",        "Create/manage promotions, write product copy, analyse campaign performance."),
    _AGENT_TOOL("analytics_agent",        "Generate sales reports, revenue breakdowns, and business KPIs."),
]


class Orchestrator:
    """Multi-agent coordinator for the e-commerce platform."""

    def __init__(self, db_path: Path, api_key: Optional[str] = None) -> None:
        key = api_key or os.environ.get("ANTHROPIC_API_KEY")
        self._client = anthropic.AsyncAnthropic(api_key=key)
        self._agents = {
            "catalog_agent":          CatalogAgent(db_path, key),
            "inventory_agent":        InventoryAgent(db_path, key),
            "order_agent":            OrderAgent(db_path, key),
            "customer_service_agent": CustomerServiceAgent(db_path, key),
            "marketing_agent":        MarketingAgent(db_path, key),
            "analytics_agent":        AnalyticsAgent(db_path, key),
        }
        self._wire_peers()

    def _wire_peers(self) -> None:
        """Inject direct peer references so agents can call each other without
        going through the orchestrator."""
        a = self._agents
        # Order Agent verifies stock + product details before placing an order
        a["order_agent"].set_peers({
            "inventory_agent": a["inventory_agent"],
            "catalog_agent":   a["catalog_agent"],
        })
        # Customer Service fetches live order status directly from Order Agent
        a["customer_service_agent"].set_peers({
            "order_agent": a["order_agent"],
        })
        # Analytics enriches reports with product/category metadata from Catalog
        a["analytics_agent"].set_peers({
            "catalog_agent": a["catalog_agent"],
        })
        # Marketing grounds campaigns in real sales data from Analytics
        a["marketing_agent"].set_peers({
            "analytics_agent": a["analytics_agent"],
        })

    async def _call_specialist(self, agent_name: str, query: str, log: list[dict]) -> str:
        agent = self._agents.get(agent_name)
        if not agent:
            return f"Unknown agent: {agent_name}"
        logger.info("→ %s: %s", agent_name, query[:80])
        log.append({"agent": agent_name, "query": query})
        result = await agent.process(query)
        # Bubble up any peer-to-peer calls the specialist made
        for peer_call in agent.peer_log:
            log.append({
                "agent": f"  {peer_call['from']} ──▶ {peer_call['to']}",
                "query": peer_call["query"],
                "peer": True,
            })
        return result

    async def chat(
        self, user_message: str, history: Optional[list[dict]] = None, log: Optional[list[dict]] = None,
    ) -> tuple[str, list[dict]]:
        """
        Process a user message and return (response, routing_log).
        routing_log shows which specialist agents were invoked.
        history is the earlier turns, oldest first, as {"role", "content"} text pairs.
        Pass an empty list as log to see which agents had started if this raises.
        """
        log = [] if log is None else log
        messages: list[dict] = [*(history or []), {"role": "user", "content": user_message}]

        while True:
            response = await self._client.messages.create(
                model="claude-sonnet-4-6",
                max_tokens=3000,
                system=_SYSTEM,
                tools=_TOOLS,
                messages=messages,
            )
            messages.append({"role": "assistant", "content": response.content})

            if response.stop_reason == "end_turn":
                text = "\n".join(b.text for b in response.content if hasattr(b, "text"))
                return text, log

            if response.stop_reason == "tool_use":
                results = []
                for block in response.content:
                    if block.type == "tool_use":
                        specialist_response = await self._call_specialist(
                            block.name, block.input.get("query", ""), log
                        )
                        results.append({
                            "type": "tool_result",
                            "tool_use_id": block.id,
                            "content": specialist_response,
                        })
                messages.append({"role": "user", "content": results})
            else:
                # Cut off (max_tokens, refusal...): keep the text, and warn if agents had started
                text = "\n".join(b.text for b in response.content if hasattr(b, "text"))
                notice = "This reply was cut short."
                if log:
                    notice += (" Part of your request may already be done, so ask what happened "
                               "before repeating an order or refund.")
                return f"{text}\n\n{notice}".strip(), log
