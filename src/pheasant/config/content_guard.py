"""The sensitive content guard's settings, nested under ``security``.

Split out of ``schema.py`` (whose size is ratcheted) like the identity and
live sources settings; constructed from its annotation like any other section.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from pheasant.config.model import ModelMixin


@dataclass
class ContentGuardSettings(ModelMixin):
    """The sensitive content guard (``security/content_guard.py``).

    Off on the standalone table, so its payloads stay byte-identical; on in
    pheasant-kb. ``actions`` maps a category (secrets, identifiers, contact,
    personal, custom) to mask, hold, block or allow; an Admin overrides any
    of it at runtime, per knowledge base (``region_settings`` section
    ``content_guard``).
    """

    enabled: bool = False
    actions: dict[str, str] = field(default_factory=dict)
    custom_patterns: list[str] = field(default_factory=list)
    #: Whether a connector declaring the business-contact exception (GTM's
    #: company research) keeps company emails and phone numbers.
    business_contact_exception: bool = True

    def __post_init__(self) -> None:
        from pheasant.security.content_guard import validate_actions, validate_patterns

        self.actions = validate_actions(self.actions or {})
        self.custom_patterns = validate_patterns(self.custom_patterns or [])
