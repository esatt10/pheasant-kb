from __future__ import annotations

import re
from dataclasses import dataclass

from pheasant.config.model import ModelMixin

WEBSET_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
TABLE_NAME = re.compile(r"^[a-z][a-z0-9_]{0,62}$")


@dataclass
class ExaWebsetSettings(ModelMixin):
    webset_id: str
    table_name: str = "webset"
    evidence: bool = True
    contact_enrichments: bool = False

    def __post_init__(self) -> None:
        if not WEBSET_ID.match(str(self.webset_id or "")):
            raise ValueError("exa_webset.webset_id holds 1 to 128 letters, digits, '-' or '_'")
        if not TABLE_NAME.match(str(self.table_name or "")):
            raise ValueError(
                "exa_webset.table_name is a lowercase letter, then lowercase letters, "
                "digits or '_' (at most 63)"
            )
        if self.table_name in ("evidence", "references", "schema"):
            raise ValueError("exa_webset.table_name cannot be evidence, references or schema")
