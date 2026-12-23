"""Test machinery every integration module shares: the base of its contract suite.

managed by template-core: ``make update`` improves it in every app, so don't edit it here. Live
tests use ``tests/live.py``. ``dk deps check`` finds suites by this class's import, so keep
``from tests.outbound import ContractSuite``.
"""

from typing import ClassVar

import pytest


class ContractSuite:
    """The base of a port's contract suite: what every implementation of the port must do.

    A suite (``tests/modules/<name>/contract.py``) subclasses it with async ``test_*`` methods
    that take a ``port`` fixture. Every implementation, the fake included, runs the suite by
    subclassing it in ``test_contract.py`` as a ``Test*`` class with ``implementation`` (the class
    under test, checked against what ``port`` returns) and the ``port`` fixture, set up as the
    suite's docstring says.
    """

    pytestmark: ClassVar[list[pytest.MarkDecorator]] = [pytest.mark.anyio]
    implementation: ClassVar[type]

    @pytest.fixture(autouse=True)
    def runs_the_implementation(self, port: object) -> None:
        """Each test runs against ``implementation``, as the class says (and a check can see)."""
        assert isinstance(port, self.implementation), (
            f"the port fixture returned a {type(port).__name__}, "
            f"not the {self.implementation.__name__} this class names"
        )
