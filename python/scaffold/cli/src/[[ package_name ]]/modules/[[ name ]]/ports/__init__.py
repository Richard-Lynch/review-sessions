"""The module's seam: the use cases its commands call (inbound).

It drives other modules through their ports, and needs the time through ``common``'s ``Clock``;
add a driven port of its own (``outbound.py``, an async ``Protocol``) only when no module has it.
"""
