from __future__ import annotations

from pheasant_capture.ai_history.readers import claude_code, codex

HOOKS = {reader.PRODUCT: reader for reader in (claude_code, codex)}
