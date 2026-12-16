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
    from pheasant.services import kb_scope, source_browser

    context = SimpleNamespace(knowledge_base=lambda kb: kb)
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
        builder_summary._document(context, "kb", "source", "a.md", "a")


def test_shared_summary_uses_preview_access_and_transport(monkeypatch):
    from pheasant.services import content_guard, kb_scope, source_browser

    actor = SimpleNamespace(is_person=False, principal="shared-token")
    monkeypatch.setattr(builder_summary, "current_identity", lambda: actor)
    context = SimpleNamespace(knowledge_base=lambda kb: kb)
    seen = []
    monkeypatch.setattr(
        kb_scope, "require_source", lambda ctx, kb, source: seen.append((kb, source))
    )
    row = dict(id="a", source_id="source", relative_path="a.md", sha256="v1")
    monkeypatch.setattr(source_browser, "_resolve", lambda *args: row)
    monkeypatch.setattr(source_browser, "_content", lambda *args: ("safe text", None, None, None))
    monkeypatch.setattr(content_guard, "refuse_masked", lambda *args: None)
    monkeypatch.setattr(content_guard, "policy_for", lambda *args: None)
    monkeypatch.setattr(
        builder_summary.guard,
        "Scanner",
        lambda *args, **kwargs: SimpleNamespace(_scan_text=lambda *args: (None, False, set())),
    )
    with kb_scope.searching_across(("kb",)):
        assert builder_summary._document(context, "kb", "source", "a.md", "a")[0] is actor
        with pytest.raises(ValueError, match="origin unavailable"):
            builder_summary._document(context, "other", "source", "a.md", "a")
    assert seen == [("kb", "source")]
