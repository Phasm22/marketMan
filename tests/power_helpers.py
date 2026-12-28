"""Shared by the tests that run goals through run_goal. Not a conftest: import what you need.

The conftest `goal` fixture is a plain draft goal, which the power gate now blocks. Importing `goal` from here
overrides it per module with a grandfathered copy (so lifecycle tests are not about the gate); `fresh` is the gated twin.
"""
import pytest

from desk import goals


def full(goal):
    """Every Goal field, `grandfathered` included (goals.config leaves it out of the ledger)."""
    return goal.model_dump(mode='json')


@pytest.fixture
def goal(goal):
    """Overrides the conftest fixture of the same name: the same goal, grandfathered."""
    return goals.Goal.model_validate({**full(goal), 'grandfathered': True})


@pytest.fixture
def fresh(goal):
    """The same goal without grandfathering: subject to the draft power gate."""
    return goals.Goal.model_validate({**full(goal), 'grandfathered': False})
