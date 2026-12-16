from types import SimpleNamespace

from pheasant.services import ingest_monitor, sync_pipelines


def test_detection_separates_successful_provider_checks_from_failed_attempts(monkeypatch):
    context = SimpleNamespace(
        config=SimpleNamespace(
            sync=SimpleNamespace(
                scheduler=SimpleNamespace(
                    enabled=True,
                    interval_seconds=60,
                )
            )
        )
    )
    monkeypatch.setattr(sync_pipelines, "_source_config", lambda *args: object())
    monkeypatch.setattr(
        sync_pipelines,
        "_schedule",
        lambda *args: {
            "mode": "adaptive",
            "label": "Adaptive checks",
        },
    )
    monkeypatch.setattr(
        sync_pipelines,
        "_web_schedule",
        lambda *args: (
            {
                "ok": {"checked_at": 100, "status": 200},
                "not_modified": {"checked_at": 200, "status": 304},
                "failed": {"checked_at": 300, "status": 500},
            },
            {"item_count": 4},
        ),
    )
    result = ingest_monitor.detection_for(context, {"name": "web", "type": "web_collection"})
    assert result["mode"] == "adaptive"
    assert result["last_provider_check_at"] == "1970-01-01T00:03:20+00:00"
    assert result["coverage"] == {"checked": 2, "listed": 4}
    other = ingest_monitor.detection_for(context, {"name": "other", "type": "repository"})
    assert other["last_provider_check_at"] is None and other["coverage"] is None
