"""Live sources: other systems searched at question time.

``policy`` decides which of a server's tools pheasant may call (reads only),
``client`` makes one call within a deadline, ``hits`` turns what came back into
search results, ``arm`` runs every live source of a search side by side and
records each call (span, metrics, ``audit`` row), ``keep`` stores a result
someone chose to keep, and ``connector`` indexes the kept ones as documents of
their source. The operations both surfaces expose are in
``services/live_sources.py``. See ``docs/how-to/live-sources.md``.
"""
