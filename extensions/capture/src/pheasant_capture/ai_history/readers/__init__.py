from __future__ import annotations

from pheasant_capture.ai_history.readers import antigravity, claude_code, codex, cowork, gemini_cli

HOOKS = {reader.PRODUCT: reader for reader in (claude_code, cowork, codex, antigravity, gemini_cli)}
