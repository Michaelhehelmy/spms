"""Hypothesis configuration for the property-test suite.

Use no on-disk example database (keeps runs reproducible and avoids writing
example data into the repository), a fixed pseudo-random seed for
deterministic examples, and no deadline by default, since DB-backed examples
can exceed the default 200ms deadline on slow machines. Individual tests still
override ``max_examples``.
"""

from hypothesis import settings

settings.register_profile("property", database=None, deadline=None, derandomize=True)
settings.load_profile("property")
