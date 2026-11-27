"""AI standardization layer (plan E, WP6).

Optional at runtime and never called by a batch run.  Callers outside this
package import only ``avm.ai.provider``; vendor SDKs and sockets live only in
``avm.ai.backends``.  This ``__init__`` deliberately imports nothing.
"""
