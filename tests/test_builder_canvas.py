import pytest

from pheasant.persistence.state_store import StateStore
from pheasant.services.builder_canvas import canvas
from pheasant.services.fluid import Fluid


def test_canvas_owner_access_revisions_and_readable_drafts():
    state = StateStore()
    docs = [dict(id="a", source="source", path="a.md", sha256="digest")]
    permitted = {"first", "second"}
    service = Fluid(state, lambda actor, kb: kb in permitted, lambda actor, kb: docs)
    try:
        layout = {
            "positions": {"node": {"x": 20, "y": -40}},
            "files": [dict(origin="first", id="a", source="source", path="a.md")],
        }
        assert canvas(service, "a", "kb", "first", layout, 0) == {"revision": 1}
        assert canvas(service, "a", "catalog", "catalog", layout, 0) == {"revision": 1}
        assert canvas(service, "a", "catalog", "catalog")["layout"]["files"] == layout["files"]
        assert canvas(service, "a", "catalog", "catalog")["layout"]["explicit"] is None
        assert canvas(service, "b", "catalog", "catalog")["layout"] is None
        live = {
            **layout,
            "explicit": [],
            "rules": [
                {
                    "include": True,
                    "selector": {"type": "source", "kb": "first", "source": "source"},
                },
                {
                    "include": False,
                    "selector": {
                        "type": "folder",
                        "kb": "first",
                        "source": "source",
                        "folder": "private",
                    },
                },
                {
                    "include": True,
                    "selector": {"type": "taxonomy", "kb": "first", "path": ["Topic", "Child"]},
                },
            ],
        }
        assert canvas(service, "a", "catalog", "catalog", live, 1) == {"revision": 2}
        assert canvas(service, "a", "catalog", "catalog")["layout"]["rules"] == live["rules"]
        assert canvas(service, "a", "catalog", "catalog")["layout"]["explicit"] == []
        with pytest.raises(ValueError, match="invalid canvas"):
            canvas(service, "a", "catalog", "other")
        assert canvas(service, "b", "kb", "first")["layout"] is None
        assert canvas(service, "a", "kb", "second")["layout"] is None
        assert canvas(service, "a", "kb", "first")["layout"]["positions"] == layout["positions"]
        with pytest.raises(ValueError, match="another tab"):
            canvas(service, "a", "kb", "first", layout, 0)
        docs.clear()
        assert canvas(service, "a", "kb", "first")["layout"]["files"] == []
        with pytest.raises(ValueError, match="files changed"):
            canvas(service, "a", "kb", "first", layout, 1)
        permitted.clear()
        with pytest.raises(ValueError, match="unavailable"):
            canvas(service, "a", "kb", "first")
        with pytest.raises(ValueError, match="unavailable"):
            canvas(service, "a", "built", "first")
    finally:
        state.close()
