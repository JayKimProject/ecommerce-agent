"""Base agent: Claude tool-use loop shared by all specialist agents."""
from __future__ import annotations

import logging
import os
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

import anthropic

logger = logging.getLogger(__name__)


class BaseAgent(ABC):
    name: str
    role: str
    system_prompt: str

    def __init__(self, db_path: Path, api_key: str | None = None) -> None:
        self.db_path = db_path
        self._client = anthropic.AsyncAnthropic(
            api_key=api_key or os.environ.get("ANTHROPIC_API_KEY")
        )
        self._peers: dict[str, "BaseAgent"] = {}
        # Records every peer call made during the last process() run
        self.peer_log: list[dict] = []

    # ── Peer wiring ────────────────────────────────────────────────────────

    def set_peers(self, peers: dict[str, "BaseAgent"]) -> None:
        """Inject peer agent references so this agent can delegate directly."""
        self._peers = peers

    def get_peer_tools(self) -> list[dict]:
        """Return Claude tool definitions for available peer agents.
        Subclasses override this to expose specific peers as tools."""
        return []

    async def call_peer(self, agent_name: str, query: str) -> str:
        """Call a peer agent by name and return its response as a string."""
        peer = self._peers.get(agent_name)
        if not peer:
            return f"Peer agent '{agent_name}' is not wired to {self.name}."
        logger.info("[%s] ──peer──▶ [%s]: %s", self.name, agent_name, query[:80])
        self.peer_log.append({"from": self.name, "to": agent_name, "query": query})
        return await peer.process(query)

    # ── Core tool-use loop ─────────────────────────────────────────────────

    @abstractmethod
    def get_tools(self) -> list[dict]:
        """Return Claude tool definitions for this agent's own tools."""

    @abstractmethod
    async def call_tool(self, name: str, arguments: dict) -> Any:
        """Execute a tool call and return the string result."""

    async def process(self, message: str) -> str:
        """Run the agentic tool-use loop and return a final text response."""
        self.peer_log = []
        messages: list[dict] = [{"role": "user", "content": message}]
        # Own tools + peer-agent tools merged for Claude
        all_tools = self.get_tools() + self.get_peer_tools()

        while True:
            response = await self._client.messages.create(
                model="claude-sonnet-4-6",
                max_tokens=2048,
                system=self.system_prompt,
                tools=all_tools,
                messages=messages,
            )
            messages.append({"role": "assistant", "content": response.content})

            if response.stop_reason == "end_turn":
                return "\n".join(b.text for b in response.content if hasattr(b, "text"))

            if response.stop_reason == "tool_use":
                results = []
                for block in response.content:
                    if block.type == "tool_use":
                        logger.info("[%s] tool: %s(%s)", self.name, block.name, block.input)
                        try:
                            output = await self.call_tool(block.name, block.input)
                        except Exception as exc:
                            output = f"Error: {exc}"
                        results.append({
                            "type": "tool_result",
                            "tool_use_id": block.id,
                            "content": str(output),
                        })
                messages.append({"role": "user", "content": results})
            else:
                # Cut off (max_tokens, refusal...): tools may already have saved something
                text = "\n".join(b.text for b in response.content if hasattr(b, "text"))
                return (f"{text}\n\n[This reply was cut short ({response.stop_reason}). Actions may already be done: "
                        "check the records before repeating any.]").strip()


def _tool(name: str, description: str, properties: dict, required: list[str] | None = None) -> dict:
    """Shorthand for building a Claude tool definition."""
    return {
        "name": name,
        "description": description,
        "input_schema": {
            "type": "object",
            "properties": properties,
            "required": required or list(properties.keys()),
        },
    }
