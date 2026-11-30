"""Prereasoner's test suites; tests/run_all.py runs them in order. A hermetic suite run by tests/run_all.py
(PREREASONER_HERMETIC) reads the stock bge-m3 vectors and the Decisions API's answers it needs from their record
(tests/recorded.py), as the public CI's job, which has no model stack and no key, must."""
import os

if os.environ.get("PREREASONER_HERMETIC") == "1":
    from tests import recorded

    recorded.install()
