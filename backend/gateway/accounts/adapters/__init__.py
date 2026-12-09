"""Built-in provider-account adapters.

Importing this package registers the Codex and Antigravity adapters in
``ADAPTERS``. ``backend.main`` imports it for its side effect.
"""

from backend.gateway.accounts.adapter import ADAPTERS

from .antigravity import AntigravityAdapter
from .codex import CodexAdapter

ADAPTERS.setdefault("codex_login", CodexAdapter())
ADAPTERS.setdefault("antigravity_login", AntigravityAdapter())

__all__ = ["AntigravityAdapter", "CodexAdapter"]
