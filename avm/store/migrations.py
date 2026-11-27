"""Versioned schema migrations for the app store.

``MIGRATIONS`` is an append-only list: never edit a released migration, add
the next one. ``migrate(db)`` applies the pending ones in order, each inside
its own ``BEGIN IMMEDIATE`` transaction, and records it in
``schema_migrations``. Running it again is a no-op. Statements are run one by
one (no ``executescript``, which would commit implicitly).

Tables (migration 1):

* ``library_revisions``: one row per library change set (a CSV import or an
  admin edit). A run pins a revision; "the library as of revision N" is a query.
* ``assumption_cells``: identity of one library row (C.8 key columns).
* ``assumption_versions``: append-only values of a cell (low/base/high, unit,
  source, as_of, source_quality, notes, editor, created_at, reason).
* ``batches``, ``runs``: batch and run registry, each with source path + sha256.
* ``valuations``: one row per loan per run (headline columns + full row JSON).
* ``flags``: validation flags per loan per run.
* ``documents``: index of files under the data root (path, sha256, doc_type, loan_id).
* ``admin_edits``: append-only log of admin actions.

Migration 3 adds ``run_files``: each output file a run wrote (document key,
kind, loan, sha256, size), immutable.

Triggers make ``library_revisions``, ``assumption_cells``,
``assumption_versions`` and ``admin_edits`` immutable at the database level.
Migration 4 adds BEFORE INSERT guards so ``INSERT OR REPLACE`` cannot replace
a row of these tables (or of ``run_files``).

Migration 5 adds ``doc_classifications``: the document kind and dates read from
a file's first two pages, keyed by the file's sha256 (``avm.store.classifications``).
Migration 6 adds the property type and subtype to it.
Migration 7 adds ``extracts``: every MetIQ extract, one live row per key plus archived rows
(``avm.store.extracts``), the once-only store that replaced ``{data_root}/extracts/*.json``.
"""

from __future__ import annotations

from dataclasses import dataclass

from avm.store.db import Database, utc_now


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    statements: tuple[str, ...]


def _immutable(table: str) -> tuple[str, ...]:
    return (
        f"""CREATE TRIGGER {table}_no_update BEFORE UPDATE ON {table}
            BEGIN SELECT RAISE(ABORT, '{table} rows are immutable'); END""",
        f"""CREATE TRIGGER {table}_no_delete BEFORE DELETE ON {table}
            BEGIN SELECT RAISE(ABORT, '{table} rows are immutable'); END""",
    )


M1 = Migration(
    1,
    "core schema",
    (
        """CREATE TABLE library_revisions (
            revision      INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at    TEXT NOT NULL,
            editor        TEXT NOT NULL,
            kind          TEXT NOT NULL CHECK (kind IN ('import', 'edit')),
            note          TEXT,
            source_path   TEXT,
            source_sha256 TEXT
        )""",
        """CREATE TABLE assumption_cells (
            id               INTEGER PRIMARY KEY AUTOINCREMENT,
            cell_key         TEXT NOT NULL UNIQUE,
            property_type    TEXT,
            subtype          TEXT,
            cbsa_code        TEXT,
            state            TEXT,
            unit_type        TEXT,
            quality          INTEGER CHECK (quality IS NULL OR quality BETWEEN 1 AND 5),
            field            TEXT NOT NULL,
            year_index       INTEGER CHECK (year_index IS NULL OR year_index >= 1),
            created_revision INTEGER NOT NULL REFERENCES library_revisions (revision)
        )""",
        """CREATE TABLE assumption_versions (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            cell_id        INTEGER NOT NULL REFERENCES assumption_cells (id),
            version        INTEGER NOT NULL CHECK (version >= 1),
            revision       INTEGER NOT NULL REFERENCES library_revisions (revision),
            low            REAL,
            base           REAL NOT NULL,
            high           REAL,
            unit           TEXT NOT NULL,
            source         TEXT NOT NULL,
            as_of          TEXT NOT NULL,
            source_quality INTEGER NOT NULL CHECK (source_quality BETWEEN 1 AND 5),
            notes          TEXT,
            editor         TEXT NOT NULL,
            created_at     TEXT NOT NULL,
            reason         TEXT,
            UNIQUE (cell_id, version),
            UNIQUE (cell_id, revision),
            CHECK (low IS NULL OR low <= base),
            CHECK (high IS NULL OR high >= base)
        )""",
        *_immutable("library_revisions"),
        *_immutable("assumption_cells"),
        *_immutable("assumption_versions"),
        """CREATE TABLE batches (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            label           TEXT NOT NULL UNIQUE,
            as_of           TEXT,
            manifest_path   TEXT,
            manifest_sha256 TEXT,
            registered_at   TEXT NOT NULL
        )""",
        """CREATE TABLE runs (
            id                INTEGER PRIMARY KEY AUTOINCREMENT,
            batch_id          INTEGER NOT NULL REFERENCES batches (id),
            run_key           TEXT NOT NULL UNIQUE,
            started_at        TEXT,
            finished_at       TEXT,
            code_version      TEXT,
            config_hash       TEXT,
            library_revision  INTEGER REFERENCES library_revisions (revision),
            library_revision_source TEXT CHECK (library_revision_source IN ('manifest', 'registered', 'inferred')),
            counts_json       TEXT,
            manifest_path     TEXT,
            manifest_sha256   TEXT,
            valuations_path   TEXT,
            valuations_sha256 TEXT,
            validation_path   TEXT,
            validation_sha256 TEXT,
            indexed_at        TEXT NOT NULL
        )""",
        """CREATE TABLE valuations (
            id               INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id           INTEGER NOT NULL REFERENCES runs (id),
            loan_id          TEXT NOT NULL,
            property_name    TEXT,
            property_type    TEXT,
            cbsa_code        TEXT,
            as_of            TEXT,
            status           TEXT NOT NULL,
            value_reconciled REAL,
            value_low        REAL,
            value_high       REAL,
            value_cap        REAL,
            value_dcf        REAL,
            value_indexed    REAL,
            change_pct       REAL,
            ltv              REAL,
            n_fail           INTEGER,
            n_warn           INTEGER,
            workbook_path    TEXT,
            row_json         TEXT NOT NULL,
            UNIQUE (run_id, loan_id)
        )""",
        """CREATE TABLE flags (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id      INTEGER NOT NULL REFERENCES runs (id),
            seq         INTEGER NOT NULL,
            loan_id     TEXT,
            rule_code   TEXT NOT NULL,
            severity    TEXT NOT NULL CHECK (severity IN ('fail', 'warn', 'info')),
            message     TEXT NOT NULL,
            field       TEXT,
            observed    REAL,
            threshold   REAL,
            source_file TEXT,
            locator     TEXT,
            UNIQUE (run_id, seq)
        )""",
        """CREATE TABLE documents (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            path        TEXT NOT NULL UNIQUE,
            sha256      TEXT NOT NULL,
            size        INTEGER,
            doc_type    TEXT NOT NULL,
            loan_id     TEXT,
            batch_label TEXT,
            indexed_at  TEXT NOT NULL
        )""",
        """CREATE TABLE admin_edits (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            ts          TEXT NOT NULL,
            editor      TEXT NOT NULL,
            entity      TEXT NOT NULL,
            entity_id   TEXT,
            action      TEXT NOT NULL,
            detail_json TEXT,
            reason      TEXT
        )""",
        *_immutable("admin_edits"),
    ),
)

M2 = Migration(
    2,
    "query indexes",
    (
        "CREATE INDEX ix_cells_type_cbsa ON assumption_cells (property_type, cbsa_code, field)",
        "CREATE INDEX ix_versions_cell_rev ON assumption_versions (cell_id, revision)",
        "CREATE INDEX ix_runs_batch ON runs (batch_id)",
        "CREATE INDEX ix_valuations_run ON valuations (run_id, property_type, cbsa_code)",
        "CREATE INDEX ix_flags_run_loan ON flags (run_id, loan_id)",
        "CREATE INDEX ix_documents_loan ON documents (loan_id, doc_type)",
        "CREATE INDEX ix_admin_edits_entity ON admin_edits (entity, entity_id)",
    ),
)

M3 = Migration(
    3,
    "run-scoped output files",
    (
        # One row per output file a run produced: the document key it was written to and the
        # sha256 of the bytes written, so a link on an old run can tell when the file at that
        # key was later replaced by another run (WP9; GAP 2 of the store review).
        """CREATE TABLE run_files (
            id       INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id   INTEGER NOT NULL REFERENCES runs (id),
            path     TEXT NOT NULL,
            kind     TEXT NOT NULL,
            loan_id  TEXT,
            sha256   TEXT NOT NULL,
            size     INTEGER,
            UNIQUE (run_id, path)
        )""",
        *_immutable("run_files"),
        "CREATE INDEX ix_run_files_run_loan ON run_files (run_id, loan_id)",
    ),
)

def _no_replace(table: str, same_row: str) -> str:
    """A BEFORE INSERT guard: an insert that would replace an existing row is aborted.

    ``INSERT OR REPLACE`` deletes the conflicting row without firing DELETE triggers (unless
    ``recursive_triggers`` is on), so the immutability triggers above do not see it. A BEFORE
    INSERT trigger runs before the conflict is resolved, whatever the connection settings.
    ``same_row`` lists the unique keys the new row could collide with.
    """
    return (
        f"""CREATE TRIGGER {table}_no_replace BEFORE INSERT ON {table}
            WHEN EXISTS (SELECT 1 FROM {table} WHERE {same_row})
            BEGIN SELECT RAISE(ABORT, '{table} rows are immutable (insert would replace a row)'); END"""
    )


M4 = Migration(
    4,
    "immutable tables: no INSERT OR REPLACE",
    (
        _no_replace("library_revisions", "revision = NEW.revision"),
        _no_replace("assumption_cells", "id = NEW.id OR cell_key = NEW.cell_key"),
        _no_replace(
            "assumption_versions",
            "id = NEW.id OR (cell_id = NEW.cell_id AND version = NEW.version) "
            "OR (cell_id = NEW.cell_id AND revision = NEW.revision)",
        ),
        _no_replace("admin_edits", "id = NEW.id"),
        _no_replace("run_files", "id = NEW.id OR (run_id = NEW.run_id AND path = NEW.path)"),
    ),
)

M5 = Migration(
    5,
    "document classifications",
    (
        # 2026-11-21 (user: "Store the classification in the db with hash so we don't repeat"): the kind and dates a
        # small model read from a file's first two pages, one row per file sha256; the prompt that produced it is
        # recorded, and a row from an older prompt is read again and replaced (avm.store.classifications)
        """CREATE TABLE doc_classifications (
            sha256      TEXT PRIMARY KEY,
            doc_type    TEXT NOT NULL CHECK (doc_type IN ('appraisal', 'operating_statement', 'rent_roll', 'other')),
            reason      TEXT NOT NULL DEFAULT '',
            as_of_date  TEXT,
            as_of_quote TEXT NOT NULL DEFAULT '',
            periods     TEXT NOT NULL DEFAULT '[]',
            file_name   TEXT NOT NULL,
            model       TEXT NOT NULL,
            template_id TEXT NOT NULL,
            ai_run_id   TEXT,
            created_at  TEXT NOT NULL
        )""",
    ),
)

M6 = Migration(
    6,
    "property type in document classifications",
    (
        # 2026-11-21 (user: "move any and all classification to AI"): the property type and subtype MetIQ read
        "ALTER TABLE doc_classifications ADD COLUMN property_type TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE doc_classifications ADD COLUMN property_subtype TEXT NOT NULL DEFAULT ''",
    ),
)

M7 = Migration(
    7,
    "AI extracts",
    (
        # 2026-11-22 (user: "start saving all the inputs that we extract from the documents into the database ... still
        # only read the documents one time"): every MetIQ extract (avm.store.extracts.SqliteExtractStore), the whole
        # ExtractEntry as JSON in ``entry``. ``key`` is the file sha256 or a key derived from it (statement, rent-roll
        # chunk, appraisal part). One live row per key; superseded rows stay as archived rows, so a key once read is
        # never read again (V-AI-02). Rows are never deleted; a live row may move draft -> reviewed once, or be archived
        # once; an archived row never changes.
        """CREATE TABLE extracts (
            id             INTEGER PRIMARY KEY,
            key            TEXT NOT NULL,
            doc_type       TEXT NOT NULL,
            loan_id        TEXT,
            status         TEXT NOT NULL CHECK (status IN ('draft', 'reviewed')),
            ai_run_id      TEXT,
            created_at     TEXT NOT NULL,
            reviewed_by    TEXT,
            reviewed_at    TEXT,
            entry          TEXT NOT NULL,
            archived_at    TEXT,
            archive_reason TEXT,
            stored_at      TEXT NOT NULL
        )""",
        "CREATE UNIQUE INDEX extracts_live_key ON extracts (key) WHERE archived_at IS NULL",
        "CREATE INDEX extracts_key ON extracts (key)",
        "CREATE INDEX extracts_loan ON extracts (loan_id, doc_type)",
        """CREATE TRIGGER extracts_no_delete BEFORE DELETE ON extracts
            BEGIN SELECT RAISE(ABORT, 'extracts rows are never deleted'); END""",
        """CREATE TRIGGER extracts_update_rules BEFORE UPDATE ON extracts
            WHEN OLD.archived_at IS NOT NULL
              OR NEW.key IS NOT OLD.key OR NEW.doc_type IS NOT OLD.doc_type OR NEW.loan_id IS NOT OLD.loan_id
              OR NEW.created_at IS NOT OLD.created_at OR NEW.id IS NOT OLD.id
              OR (NEW.archived_at IS NOT NULL AND (NEW.status IS NOT OLD.status OR NEW.entry IS NOT OLD.entry))
              OR (NEW.archived_at IS NULL AND NOT (OLD.status = 'draft' AND NEW.status = 'reviewed'))
            BEGIN SELECT RAISE(ABORT, 'extracts: only draft -> reviewed once, or archive once'); END""",
        _no_replace("extracts", "id = NEW.id OR (key = NEW.key AND archived_at IS NULL AND NEW.archived_at IS NULL)"),
    ),
)

M8 = Migration(
    8,
    "document history",
    (
        # 2026-11-22 (user: "Over time we add more operating statements and rent rolls"; "I want tenants from rent rolls
        # if not residential or storage"): figures from each stored MetIQ read, one set per loan and source file
        # (avm.store.history). Derived from the extracts table (no AI): prepare replaces a file's rows when it
        # records that file again; files no longer uploaded keep their rows.
        """CREATE TABLE rent_roll_snapshots (
            loan_id             TEXT NOT NULL,
            file_sha256         TEXT NOT NULL,
            file_name           TEXT NOT NULL,
            as_of_date          TEXT,
            property_type       TEXT,
            nra_sf              REAL,
            total_sf            REAL,
            occupied_sf         REAL,
            unit_count          INTEGER,
            occupied_units      INTEGER,
            occupancy           REAL,
            inplace_rent_annual REAL,
            row_count           INTEGER NOT NULL,
            recorded_at         TEXT NOT NULL,
            PRIMARY KEY (loan_id, file_sha256)
        )""",
        """CREATE TABLE rent_roll_tenants (
            loan_id              TEXT NOT NULL,
            file_sha256          TEXT NOT NULL,
            as_of_date           TEXT,
            row_no               INTEGER NOT NULL,
            suite_id             TEXT NOT NULL,
            tenant_name          TEXT,
            status               TEXT NOT NULL,
            space_type           TEXT,
            area_sf              REAL,
            lease_start          TEXT,
            lease_exp            TEXT,
            rent_annual          REAL,
            rent_psf_year        REAL,
            recovery_structure   TEXT,
            recovery_type        TEXT,
            market_rent_psf_year REAL,
            PRIMARY KEY (loan_id, file_sha256, row_no)
        )""",
        "CREATE INDEX rent_roll_tenants_name ON rent_roll_tenants (tenant_name)",
        """CREATE TABLE statement_periods (
            loan_id      TEXT NOT NULL,
            file_sha256  TEXT NOT NULL,
            file_name    TEXT NOT NULL,
            col          INTEGER NOT NULL,
            label        TEXT NOT NULL,
            period_start TEXT NOT NULL,
            period_end   TEXT NOT NULL,
            months       INTEGER NOT NULL,
            basis        TEXT NOT NULL,
            egi          REAL,
            opex         REAL,
            noi          REAL,
            noi_stated   INTEGER NOT NULL,
            recorded_at  TEXT NOT NULL,
            PRIMARY KEY (loan_id, file_sha256, col)
        )""",
        "CREATE INDEX statement_periods_end ON statement_periods (loan_id, period_end, months)",
        """CREATE TABLE statement_lines (
            loan_id     TEXT NOT NULL,
            file_sha256 TEXT NOT NULL,
            col         INTEGER NOT NULL,
            period_end  TEXT NOT NULL,
            months      INTEGER NOT NULL,
            label       TEXT NOT NULL,
            line_no     INTEGER NOT NULL,
            line_code   TEXT NOT NULL,
            line_label  TEXT NOT NULL,
            section     TEXT NOT NULL,
            amount      REAL,
            PRIMARY KEY (loan_id, file_sha256, col, line_no)
        )""",
        """CREATE TABLE appraisal_facts (
            loan_id             TEXT NOT NULL,
            file_sha256         TEXT NOT NULL,
            file_name           TEXT,
            date_of_value       TEXT,
            appraiser           TEXT,
            value_as_is         REAL,
            value_as_stabilized REAL,
            cap_rate            REAL,
            discount_rate       REAL,
            exit_cap_rate       REAL,
            noi                 REAL,
            egi                 REAL,
            total_opex          REAL,
            occupancy           REAL,
            nra_sf              REAL,
            recorded_at         TEXT NOT NULL,
            PRIMARY KEY (loan_id, file_sha256)
        )""",
    ),
)

M9 = Migration(
    9,
    "folder batches",
    (
        # 2026-11-22 (user: "we should be able to point it at a local folder with data. i dont want a manifest we
        # hsould do those input in the app itself before running a batch. suppress loans.csv"): a batch is a local
        # folder with one subfolder per property; its settings are kept here, not in manifest.yaml / loans.csv.
        """CREATE TABLE folder_batches (
            label            TEXT PRIMARY KEY,
            folder           TEXT NOT NULL,
            as_of            TEXT NOT NULL,
            frequency        TEXT NOT NULL,
            hold_years       INTEGER NOT NULL CHECK (hold_years BETWEEN 1 AND 30),
            discount_timing  TEXT NOT NULL,
            ncreif_vintage   TEXT NOT NULL,
            created_at       TEXT NOT NULL,
            updated_at       TEXT NOT NULL
        )""",
        # one row per property subfolder: the property id is derived from the folder name once and then kept
        """CREATE TABLE folder_batch_properties (
            label        TEXT NOT NULL REFERENCES folder_batches (label),
            loan_id      TEXT NOT NULL,
            folder_name  TEXT NOT NULL,
            include      INTEGER NOT NULL DEFAULT 1,
            PRIMARY KEY (label, loan_id),
            UNIQUE (label, folder_name)
        )""",
    ),
)

M10 = Migration(
    10,
    "appraisal market leasing assumptions",
    (
        # 2026-11-22 (user: "we should pull marekt rent and other MLAs into a structured format in the system as well.
        # we will consider later if and how we want to use that informaton in the engine"): one row per assumption
        # and space type, as the appraisal states it (MetIQ's read); recorded only, never read by the valuation
        """CREATE TABLE appraisal_mla (
            loan_id          TEXT NOT NULL,
            file_sha256      TEXT NOT NULL,
            file_name        TEXT,
            space_type_label TEXT NOT NULL,
            space_type       TEXT NOT NULL,
            name             TEXT NOT NULL,
            value            REAL,
            text             TEXT NOT NULL,
            unit             TEXT NOT NULL,
            page             INTEGER,
            quote            TEXT NOT NULL,
            recorded_at      TEXT NOT NULL,
            PRIMARY KEY (loan_id, file_sha256, space_type_label, name)
        )""",
    ),
)

M11 = Migration(
    11,
    "folder batch recovery mode",
    (
        # 2026-11-23 (user: choose whether to run with the modeled recovery structure or "apply whatever the recoveries
        # was as a % of expenses from the trailing 12 months as the go forward recovery rate"): a run setting
        "ALTER TABLE folder_batches ADD COLUMN recoveries_t12_ratio INTEGER NOT NULL DEFAULT 0",
    ),
)

M12 = Migration(
    12,
    "rent roll printed schedules",
    (
        # 2026-11-23 (user: "Build the code and logic and prompts for rent schedules"): the rent roll's printed rent and
        # recovery steps and later lease ends (MetIQ's read, after the area split), one row each, for the loan tab
        """CREATE TABLE rent_schedule (
            loan_id      TEXT NOT NULL,
            file_sha256  TEXT NOT NULL,
            file_name    TEXT,
            row_no       INTEGER NOT NULL,
            suite_id     TEXT NOT NULL,
            kind         TEXT NOT NULL,
            code         TEXT NOT NULL,
            start        TEXT NOT NULL,
            amount       REAL,
            basis        TEXT NOT NULL,
            status       TEXT NOT NULL,
            page         INTEGER,
            quote        TEXT NOT NULL,
            note         TEXT NOT NULL,
            recorded_at  TEXT NOT NULL,
            PRIMARY KEY (loan_id, file_sha256, row_no)
        )""",
    ),
)

M13 = Migration(
    13,
    "loan terms and schedule",
    (
        # P2 (LOAN_SCHEDULE_PLAN 5.2): the loan's terms as used by one batch (template or override) and its forecast
        # schedule, for the monitor's Loan tab.  Replaced per (loan, batch) on each recording.
        """CREATE TABLE loan_terms (
            loan_id       TEXT NOT NULL,
            batch         TEXT NOT NULL,
            debt_status   TEXT NOT NULL,
            loan_input_hash TEXT,
            terms_json    TEXT NOT NULL,
            payment       REAL,
            balloon       REAL,
            maturity      TEXT,
            reviewed_by   TEXT,
            reviewed_at   TEXT,
            recorded_at   TEXT NOT NULL,
            PRIMARY KEY (loan_id, batch)
        )""",
        """CREATE TABLE loan_schedule (
            loan_id       TEXT NOT NULL,
            batch         TEXT NOT NULL,
            k             INTEGER NOT NULL,
            due_date      TEXT NOT NULL,
            accrual_start TEXT NOT NULL,
            accrual_end   TEXT NOT NULL,
            days          INTEGER NOT NULL,
            rate          REAL NOT NULL,
            begin_balance REAL NOT NULL,
            interest      REAL NOT NULL,
            principal     REAL NOT NULL,
            balloon       REAL NOT NULL,
            payment       REAL NOT NULL,
            end_balance   REAL NOT NULL,
            recorded_at   TEXT NOT NULL,
            PRIMARY KEY (loan_id, batch, k)
        )""",
    ),
)

M14 = Migration(
    14,
    "folder batch market rent from appraisal",
    (
        # plan 3.7 (P3): the batch's indexed appraisal market rent toggle; NULL = the Config default (off)
        "ALTER TABLE folder_batches ADD COLUMN market_rent_from_appraisal INTEGER",
    ),
)

M15 = Migration(
    15,
    "appraisal MLA profiles, terms, assignments and matches",
    (
        # 2026-11-26 (MLA v2 plan): the appraisal's leasing profiles (one per MLA column or category, or a narrative
        # conclusion), their printed terms (lease-year bounds, 0 = whole term) and the tenants or suites tied to them,
        # as the appraisal states them; the match of each rent-roll suite to a profile (MetIQ or the loan package).
        # appraisal_mla (migration 10) stays readable for the loans recorded before.
        """CREATE TABLE appraisal_mla_profiles (
            loan_id      TEXT NOT NULL,
            file_sha256  TEXT NOT NULL,
            file_name    TEXT,
            profile_id   TEXT NOT NULL,
            label        TEXT NOT NULL,
            scope        TEXT NOT NULL,
            space_type   TEXT NOT NULL,
            basis        TEXT NOT NULL,
            floors       TEXT NOT NULL,
            size_min_sf  REAL,
            size_max_sf  REAL,
            area_sf      REAL,
            page         INTEGER,
            quote        TEXT NOT NULL,
            recorded_at  TEXT NOT NULL,
            PRIMARY KEY (loan_id, file_sha256, profile_id)
        )""",
        """CREATE TABLE appraisal_mla_terms (
            loan_id      TEXT NOT NULL,
            file_sha256  TEXT NOT NULL,
            profile_id   TEXT NOT NULL,
            name         TEXT NOT NULL,
            from_year    INTEGER NOT NULL,
            to_year      INTEGER NOT NULL,
            value        REAL,
            text         TEXT NOT NULL,
            unit         TEXT NOT NULL,
            page         INTEGER,
            quote        TEXT NOT NULL,
            recorded_at  TEXT NOT NULL,
            PRIMARY KEY (loan_id, file_sha256, profile_id, name, from_year)
        )""",
        """CREATE TABLE appraisal_mla_assignments (
            loan_id      TEXT NOT NULL,
            file_sha256  TEXT NOT NULL,
            row_no       INTEGER NOT NULL,
            profile_id   TEXT NOT NULL,
            suite        TEXT NOT NULL,
            tenant       TEXT NOT NULL,
            area_sf      REAL,
            floor        TEXT NOT NULL,
            vacant       INTEGER NOT NULL,
            at_expiry    TEXT NOT NULL,
            page         INTEGER,
            quote        TEXT NOT NULL,
            recorded_at  TEXT NOT NULL,
            PRIMARY KEY (loan_id, file_sha256, row_no)
        )""",
        """CREATE TABLE mla_matches (
            loan_id      TEXT NOT NULL,
            file_sha256  TEXT NOT NULL,
            suite_id     TEXT NOT NULL,
            profile_id   TEXT NOT NULL,
            status       TEXT NOT NULL,
            note         TEXT NOT NULL,
            source       TEXT NOT NULL,
            recorded_at  TEXT NOT NULL,
            PRIMARY KEY (loan_id, file_sha256, suite_id)
        )""",
    ),
)

M16 = Migration(
    16,
    "folder batch appraisal leasing terms and MLA mode",
    (
        # 2026-11-26: the batch's leasing-terms toggle (NULL = the Config default) and MLA mode (NULL = the Config default)
        "ALTER TABLE folder_batches ADD COLUMN leasing_terms_from_appraisal INTEGER",
        "ALTER TABLE folder_batches ADD COLUMN mla_mode TEXT",
    ),
)

M17 = Migration(
    17,
    "loan input versions",
    (
        # 2026-11-27 (user, Fable design): each imported loan package is kept as a version of the loan's inputs; the
        # active pointer names the version the loan's inputs currently are.  Versions are never edited or deleted.
        """CREATE TABLE loan_input_versions (
            loan_id         TEXT NOT NULL,
            seq             INTEGER NOT NULL,
            package_sha256  TEXT NOT NULL,
            batch           TEXT NOT NULL,
            as_of           TEXT,
            created_at      TEXT NOT NULL,
            PRIMARY KEY (loan_id, seq),
            UNIQUE (loan_id, package_sha256)
        )""",
        """CREATE TABLE loan_active_version (
            loan_id         TEXT PRIMARY KEY,
            package_sha256  TEXT NOT NULL,
            activated_at    TEXT NOT NULL
        )""",
    ) + _immutable("loan_input_versions"),
)

M18 = Migration(
    18,
    "final transaction memo document kind",
    (
        # 2026-11-27 (user): the final transaction memo is a document kind of its own (the back-up for the appraisal's
        # market leasing).  SQLite cannot change a CHECK constraint, so the table is rebuilt with the wider list; no
        # trigger or index is on it.  Existing rows keep their kinds.
        """CREATE TABLE doc_classifications_new (
            sha256        TEXT PRIMARY KEY,
            doc_type      TEXT NOT NULL CHECK (doc_type IN ('appraisal', 'final_transaction_memo',
                                                            'operating_statement', 'rent_roll', 'other')),
            reason        TEXT NOT NULL DEFAULT '',
            as_of_date    TEXT,
            as_of_quote   TEXT NOT NULL DEFAULT '',
            periods       TEXT NOT NULL DEFAULT '[]',
            file_name     TEXT NOT NULL,
            model         TEXT NOT NULL,
            template_id   TEXT NOT NULL,
            ai_run_id     TEXT,
            created_at    TEXT NOT NULL,
            property_type TEXT NOT NULL DEFAULT '',
            property_subtype TEXT NOT NULL DEFAULT ''
        )""",
        """INSERT INTO doc_classifications_new (sha256, doc_type, reason, as_of_date, as_of_quote, periods, file_name,
            model, template_id, ai_run_id, created_at, property_type, property_subtype)
            SELECT sha256, doc_type, reason, as_of_date, as_of_quote, periods, file_name, model, template_id, ai_run_id,
            created_at, property_type, property_subtype FROM doc_classifications""",
        "DROP TABLE doc_classifications",
        "ALTER TABLE doc_classifications_new RENAME TO doc_classifications",
    ),
)

MIGRATIONS: tuple[Migration, ...] = (M1, M2, M3, M4, M5, M6, M7, M8, M9, M10, M11, M12, M13, M14, M15, M16, M17, M18)
"""Append-only. Versions must be 1..n in order."""

_LEDGER = """CREATE TABLE IF NOT EXISTS schema_migrations (
    version    INTEGER PRIMARY KEY,
    name       TEXT NOT NULL,
    applied_at TEXT NOT NULL
)"""


def applied_versions(db: Database) -> list[int]:
    """Versions recorded in ``schema_migrations`` (empty for a new file)."""
    with db.read() as con:
        con.execute(_LEDGER)
        return [r[0] for r in con.execute("SELECT version FROM schema_migrations ORDER BY version")]


def current_version(db: Database) -> int:
    """Highest applied migration version (0 for a new file)."""
    v = applied_versions(db)
    return v[-1] if v else 0


def migrate(db: Database, target: int | None = None, migrations: tuple[Migration, ...] = MIGRATIONS) -> list[int]:
    """Apply pending migrations up to ``target`` (default: latest). Returns the versions applied."""
    for i, m in enumerate(migrations, start=1):
        if m.version != i:
            raise ValueError(f"migration versions must be 1..n in order; got {m.version} at position {i}")
    target = migrations[-1].version if target is None else target
    done: list[int] = []
    for m in migrations:
        if m.version > target:
            break
        with db.write() as con:
            con.execute(_LEDGER)
            # re-check under the write lock: another process may have applied it
            if con.execute("SELECT 1 FROM schema_migrations WHERE version = ?", (m.version,)).fetchone():
                continue
            for stmt in m.statements:
                con.execute(stmt)
            con.execute(
                "INSERT INTO schema_migrations (version, name, applied_at) VALUES (?, ?, ?)",
                (m.version, m.name, utc_now()),
            )
            con.execute(f"PRAGMA user_version = {m.version}")
        done.append(m.version)
    return done


__all__ = ["MIGRATIONS", "Migration", "applied_versions", "current_version", "migrate"]
