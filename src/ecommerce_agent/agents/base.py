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

    @abstractmethod
    def get_tools(self) -> list[dict]:
        """Return Claude tool definitions for this agent."""

    @abstractmethod
    async def call_tool(self, name: str, arguments: dict) -> Any:
        """Execute a tool call and return the string result."""

    async def process(self, message: str) -> str:
        """Run the agentic tool-use loop and return a final text response."""
        messages: list[dict] = [{"role": "user", "content": message}]

        while True:
            response = await self._client.messages.create(
                model="claude-sonnet-4-6",
                max_tokens=2048,
                system=self.system_prompt,
                tools=self.get_tools(),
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
                break

        return "No response."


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
