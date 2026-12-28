"""Where the e2e suite points.

One developer's IP was pasted into conftest.py and all four test modules - five
copies of one address - which is why "45 e2e tests passing" was never
reproducible by anybody else. This is the one definition; conftest.py and the
test modules both import it.
"""
import os

BASE_URL = os.environ.get("HMEME_E2E_URL", "https://127.0.0.1:8000")
