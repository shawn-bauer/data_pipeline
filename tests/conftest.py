"""Shared pytest configuration: integration skip and recorded-Bedrock fixtures."""

from __future__ import annotations

from collections.abc import Callable, Iterator

import pytest

from tests.support.bedrock_replay import ReplayBedrockClient, network_blocked
from tests.support.container import container_runtime_available


def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    """Skip integration tests when no container runtime is usable."""
    integration = [i for i in items if i.get_closest_marker("integration")]
    if not integration or container_runtime_available():
        return
    skip = pytest.mark.skip(
        reason="no usable container runtime (docker CLI/daemon unavailable)"
    )
    for item in integration:
        item.add_marker(skip)


@pytest.fixture
def no_network() -> Iterator[None]:
    """Fail loudly if the code under test opens a network connection."""
    with network_blocked():
        yield


@pytest.fixture
def bedrock_replay(no_network: None) -> Callable[[str], ReplayBedrockClient]:
    """Factory: ``bedrock_replay("example_converse.json")`` -> replay client (no network)."""
    return ReplayBedrockClient
