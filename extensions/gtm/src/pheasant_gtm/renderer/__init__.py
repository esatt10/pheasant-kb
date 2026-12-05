"""GTM's optional page renderer: a browser that runs publisher scripts, apart.

It runs as its own container (``extensions/gtm/Dockerfile.renderer``) holding
nothing but its bearer token: no database, no model key, no share. The browser
reaches the internet only through ``egress``, which admits TLS tunnels to
public addresses and nothing else, and the HTML it returns is untrusted input
that GTM's isolated parser reads like any fetched page (``pheasant_gtm.render``
is the caller). ``python -m pheasant_gtm.renderer`` starts it.
"""
