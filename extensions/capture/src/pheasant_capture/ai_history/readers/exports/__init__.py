from __future__ import annotations

from pheasant_capture.ai_history.readers.exports import chatgpt, claude, gemini

EXPORTS = {reader.PRODUCT: reader for reader in (chatgpt, claude, gemini)}
