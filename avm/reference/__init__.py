"""WP4 reference data: assumption library, NCREIF series, geography, config.

Loaders and resolvers for ``avm_data/reference`` (C.1).  I/O lives here; the
engine never imports this package (A.2).  Submodules: ``library``,
``ncreif``, ``geo``, ``config``.
"""

from avm.reference import config, geo, library, ncreif

__all__ = ["config", "geo", "library", "ncreif"]
