"""``python -m avm.store <command>``: maintain the app store.

Commands:
  migrate                     apply pending schema migrations
  seed-library --editor NAME  import reference/assumptions/assumptions.csv (new or changed rows only)
  sync                        register runs from batches/*/output
  index-docs [--prefix P]     refresh the document index
  export-library [--revision N]   print the library as of a revision in the C.8 CSV layout
"""

from __future__ import annotations

import argparse
import sys

from avm.store.assumptions import AssumptionRepo, load_catalog
from avm.store.config import data_root, db_path
from avm.store.db import Database
from avm.store.doc_index import index_documents
from avm.store.documents import LocalFolder
from avm.store.migrations import current_version
from avm.store.sync import sync_all


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m avm.store")
    ap.add_argument("--data-root", default=None, help="data root (default $AVM_DATA_ROOT, else avm_data in the project folder)")
    ap.add_argument("--db", default=None, help="database file (default $AVM_DB_PATH, else {data_root}/app.sqlite)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("migrate")
    s = sub.add_parser("seed-library")
    s.add_argument("--editor", required=True)
    sub.add_parser("sync")
    i = sub.add_parser("index-docs")
    i.add_argument("--prefix", default="")
    e = sub.add_parser("export-library")
    e.add_argument("--revision", type=int, default=None)
    args = ap.parse_args(argv)

    root = data_root(args.data_root)
    db = Database(db_path(args.db, root))
    store = LocalFolder(root)
    if args.cmd == "migrate":
        print(f"schema version {current_version(db)} at {db.path}")
    elif args.cmd == "seed-library":
        repo = AssumptionRepo(db, load_catalog(store))
        r = repo.import_csv(store, editor=args.editor)
        print(f"revision {r.revision}: created {r.created}, updated {r.updated}, unchanged {r.unchanged}")
    elif args.cmd == "sync":
        for r in sync_all(db, store):
            state = "new" if r.created else "already registered"
            print(f"{r.batch_label}: run {r.run_id} ({state}), {r.n_valuations} loans, {r.n_flags} flags")
            for msg in r.skipped:
                print(f"  skipped: {msg}")
    elif args.cmd == "index-docs":
        print(index_documents(db, store, args.prefix))
    elif args.cmd == "export-library":
        sys.stdout.write(AssumptionRepo(db).export_csv_text(args.revision))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
