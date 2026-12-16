"""Exact authorization and fail-closed model behavior for builder summaries."""

from types import SimpleNamespace

import pytest

from pheasant.services import builder_summary


def test_summary_requires_model_and_rechecks_document(monkeypatch):
    from pheasant.assistant import answering
    from pheasant.connections import resolve
    from pheasant.services import models, region_controls

    policy = object()
    first = ("actor", {"id": "a"}, "safe text", policy)
    monkeypatch.setattr(builder_summary, "require_permission", lambda _: None)
    monkeypatch.setattr(builder_summary, "_document", lambda *args: first)
    config = SimpleNamespace(
        assistant=SimpleNamespace(enabled=True),
        models=SimpleNamespace(chat=[], selectable=True),
    )
    context = SimpleNamespace(config=config)
    monkeypatch.setattr(models, "effective", lambda context: context)
    monkeypatch.setattr(models, "config_for", lambda config, *args: config)
    monkeypatch.setattr(resolve, "environment", lambda: {})
    monkeypatch.setattr(region_controls, "require_budget", lambda: None)
    monkeypatch.setattr(answering, "resolve_llm", lambda *args, **kwargs: None)
    with pytest.raises(ValueError, match="model unavailable"):
        builder_summary.summarize(context, "kb", "source", "a.md", "a")

    monkeypatch.setattr(
        answering,
        "resolve_llm",
        lambda *args, **kwargs: SimpleNamespace(
            complete=lambda *args, **kwargs: "A short summary."
        ),
    )
    calls = iter([first, ("actor", {"id": "changed"}, "safe text", policy)])
    monkeypatch.setattr(builder_summary, "_document", lambda *args: next(calls))
    with pytest.raises(ValueError, match="changed"):
        builder_summary.summarize(context, "kb", "source", "a.md", "a")


def test_summary_rejects_missing_identity(monkeypatch):
    monkeypatch.setattr(builder_summary, "require_permission", lambda _: None)
    with pytest.raises(ValueError):
        builder_summary.summarize(None, "", "source", "a.md", "a")


def test_exact_document_selection_rejects_identity_mismatch(monkeypatch):
    from pheasant.services import fluid, kb_scope, source_browser

    service = SimpleNamespace(
        _resolve=lambda actor, heads, changes, bounds: {
            "documents": {"selected": [{"id": "a", "sha256": "v"}]}
        }
    )
    monkeypatch.setattr(fluid, "from_context", lambda context: (service, "actor"))
    monkeypatch.setattr(kb_scope, "require_source", lambda *args: None)
    monkeypatch.setattr(
        source_browser,
        "_resolve",
        lambda *args: {
            "id": "other",
            "source_id": "source",
            "relative_path": "a.md",
            "sha256": "v",
        },
    )
    with pytest.raises(ValueError, match="document unavailable"):
        builder_summary._document(None, "kb", "source", "a.md", "a")
