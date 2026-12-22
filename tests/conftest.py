"""Shared test fixtures for Just Monika."""

from __future__ import annotations

from dataclasses import dataclass
from unittest.mock import MagicMock, AsyncMock

import pytest

from monika.core.swarm import Agent, MonikaSwarm, AsyncMonikaSwarm, SwarmResult
from monika.core.tracing import Tracer


@dataclass
class MockMessage:
    content: str | None
    tool_calls: list | None = None

    def model_dump(self):
        d = {"role": "assistant", "content": self.content}
        if self.tool_calls:
            d["tool_calls"] = [tc.model_dump() for tc in self.tool_calls]
        return d


@dataclass
class MockToolCall:
    id: str
    function: MockFunction

    def model_dump(self):
        return {
            "id": self.id,
            "type": "function",
            "function": {"name": self.function.name, "arguments": self.function.arguments},
        }


@dataclass
class MockFunction:
    name: str
    arguments: str


@dataclass
class MockChoice:
    message: MockMessage


@dataclass
class MockCompletion:
    choices: list[MockChoice]


def make_completion(content: str, tool_calls=None) -> MockCompletion:
    """Create a mock ChatCompletion response."""
    return MockCompletion(choices=[MockChoice(message=MockMessage(content=content, tool_calls=tool_calls))])


def make_tool_call(name: str, arguments: str, call_id: str = "call_1") -> MockToolCall:
    """Create a mock tool call."""
    return MockToolCall(id=call_id, function=MockFunction(name=name, arguments=arguments))


@pytest.fixture
def sample_agent():
    """A basic agent for testing."""
    return Agent(
        name="test_agent",
        model="test-model",
        instructions="You are a test agent.",
    )


@pytest.fixture
def mock_swarm():
    """MonikaSwarm with a mocked OpenAI client."""
    swarm = MonikaSwarm.__new__(MonikaSwarm)
    swarm.client = MagicMock()
    swarm.shared_context = {}
    swarm.tracer = Tracer(enabled=False)
    return swarm


@pytest.fixture
def mock_async_swarm():
    """AsyncMonikaSwarm with a mocked AsyncOpenAI client."""
    swarm = AsyncMonikaSwarm.__new__(AsyncMonikaSwarm)
    swarm.client = AsyncMock()
    swarm.shared_context = {}
    swarm.tracer = Tracer(enabled=False)
    return swarm
