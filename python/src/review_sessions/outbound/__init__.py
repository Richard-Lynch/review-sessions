"""Outbound machinery every integration module shares (``make module KIND=integration``).

managed by template-core: ``make update`` improves it in every app, so don't edit it here.
``errors.py`` is the failure taxonomy each integration's port subclasses (framework-free, so a
port may import it); ``http.py`` builds the HTTP client and translates its failures into the port's
errors (adapters only: it imports httpx2).
"""
