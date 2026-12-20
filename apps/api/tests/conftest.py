"""Global pytest safety gates for integration and destructive test markers."""

import os

import pytest

from tests.integration_support.database import RUN_ENV


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("integration safety")
    group.addoption("--run-integration", action="store_true", default=False)


def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    """Skip opt-in database tests before any fixture can open a connection."""
    run_integration = (
        config.getoption("--run-integration") and os.environ.get(RUN_ENV) == "1"
    )
    integration_skip = pytest.mark.skip(reason=f"requires {RUN_ENV}=1")
    for item in items:
        if item.get_closest_marker("integration") and not run_integration:
            item.add_marker(integration_skip)
        if item.get_closest_marker("destructive"):
            item.add_marker(
                pytest.mark.skip(reason="destructive lifecycle execution is disabled")
            )
