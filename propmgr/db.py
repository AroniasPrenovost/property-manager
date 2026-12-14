"""Database connection pool and schema bootstrap.

Requires DATABASE_URL in the environment (set via .env locally or Railway's
injected env var in production).
"""
import os
from contextlib import contextmanager

import psycopg2
import psycopg2.extras
import psycopg2.pool

_pool = None

_SCHEMA = """
CREATE TABLE IF NOT EXISTS shells (
    id    TEXT PRIMARY KEY,
    name  TEXT NOT NULL,
    notes TEXT
);

CREATE TABLE IF NOT EXISTS properties (
    number  TEXT PRIMARY KEY,
    address TEXT,
    city    TEXT,
    county  TEXT,
    state   TEXT,
    zip     TEXT,
    owner   TEXT,
    notes   TEXT,
    status  TEXT
);

CREATE TABLE IF NOT EXISTS categories (
    name        TEXT PRIMARY KEY,
    aliases     JSONB    NOT NULL DEFAULT '[]',
    is_fallback BOOLEAN  NOT NULL DEFAULT FALSE,
    position    INTEGER  NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS receipts (
    id               TEXT PRIMARY KEY,
    property_number  TEXT,
    property_address TEXT,
    property_known   BOOLEAN,
    year             TEXT,
    category         TEXT,
    amount           NUMERIC(12,2),
    amount_basis     TEXT,
    is_item_circled  BOOLEAN,
    vendor           TEXT,
    receipt_date     TEXT,
    confidence       NUMERIC,
    notes            TEXT,
    needs_review     BOOLEAN NOT NULL DEFAULT FALSE,
    review_reasons   JSONB   NOT NULL DEFAULT '[]',
    agreement        NUMERIC,
    runs             JSONB,
    source_image     TEXT,
    preview_image    TEXT,
    source_filename  TEXT,
    source_hash      TEXT,
    model            TEXT,
    scanned_at       TEXT,
    edited           BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE TABLE IF NOT EXISTS rent_payments (
    property_number TEXT    NOT NULL,
    year            TEXT    NOT NULL,
    month           TEXT    NOT NULL,
    amount          NUMERIC(12,2),
    date_received   TEXT,
    format          TEXT,
    late            BOOLEAN NOT NULL DEFAULT FALSE,
    PRIMARY KEY (property_number, year, month)
);

CREATE TABLE IF NOT EXISTS rent_payment_entries (
    id              TEXT PRIMARY KEY,
    property_number TEXT NOT NULL,
    year            TEXT NOT NULL,
    month           TEXT NOT NULL,
    amount          NUMERIC(12,2),
    date_received   TEXT,
    format          TEXT,
    late            BOOLEAN NOT NULL DEFAULT FALSE,
    notes           TEXT
);

CREATE INDEX IF NOT EXISTS rpe_prop_year_month ON rent_payment_entries (property_number, year, month);

CREATE TABLE IF NOT EXISTS tenants (
    id              TEXT PRIMARY KEY,
    property_number TEXT NOT NULL,
    name            TEXT,
    phone           TEXT,
    email           TEXT
);

CREATE TABLE IF NOT EXISTS rent_history (
    id              TEXT PRIMARY KEY,
    property_number TEXT NOT NULL,
    monthly_amount  NUMERIC(12,2) NOT NULL,
    effective_date  TEXT NOT NULL,
    notes           TEXT
);

CREATE TABLE IF NOT EXISTS audit_log (
    id          TEXT PRIMARY KEY,
    ts          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    action      TEXT NOT NULL,
    entity_type TEXT NOT NULL,
    entity_id   TEXT,
    prop        TEXT,
    details     JSONB,
    username    TEXT
);

CREATE INDEX IF NOT EXISTS audit_log_ts_idx   ON audit_log (ts DESC);
CREATE INDEX IF NOT EXISTS audit_log_prop_idx ON audit_log (prop);

CREATE TABLE IF NOT EXISTS mortgages (
    id               TEXT PRIMARY KEY,
    property_number  TEXT NOT NULL UNIQUE,
    lender           TEXT,
    lender_url       TEXT,
    loan_type        TEXT,
    original_amount  NUMERIC(14,2),
    interest_rate    NUMERIC(7,3),
    loan_term_years  INTEGER,
    monthly_payment  NUMERIC(10,2),
    origination_date TEXT,
    notes            TEXT
);

CREATE TABLE IF NOT EXISTS property_items (
    id              TEXT PRIMARY KEY,
    property_number TEXT NOT NULL,
    name            TEXT NOT NULL,
    type            TEXT,
    location        TEXT,
    make            TEXT,
    model           TEXT,
    serial          TEXT,
    manual_url      TEXT,
    purchase_date   TEXT,
    cost            NUMERIC(10,2),
    status          TEXT NOT NULL DEFAULT 'active',
    notes           TEXT
);

CREATE TABLE IF NOT EXISTS vacancy_periods (
    id              TEXT PRIMARY KEY,
    property_number TEXT NOT NULL,
    start_date      TEXT NOT NULL,
    end_date        TEXT,
    notes           TEXT
);

CREATE TABLE IF NOT EXISTS public_forms (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    description TEXT,
    url         TEXT,
    position    INTEGER NOT NULL DEFAULT 0,
    active      BOOLEAN NOT NULL DEFAULT TRUE
);

CREATE TABLE IF NOT EXISTS item_service (
    id           TEXT PRIMARY KEY,
    item_id      TEXT NOT NULL REFERENCES property_items(id) ON DELETE CASCADE,
    service_date TEXT NOT NULL,
    description  TEXT,
    cost         NUMERIC(10,2),
    notes        TEXT
);

CREATE TABLE IF NOT EXISTS vendors (
    id      TEXT PRIMARY KEY,
    name    TEXT NOT NULL,
    phone   TEXT,
    website TEXT,
    notes   TEXT
);

CREATE TABLE IF NOT EXISTS property_vendors (
    property_number TEXT NOT NULL,
    vendor_id       TEXT NOT NULL REFERENCES vendors(id) ON DELETE CASCADE,
    PRIMARY KEY (property_number, vendor_id)
);

CREATE TABLE IF NOT EXISTS item_vendors (
    item_id   TEXT NOT NULL REFERENCES property_items(id) ON DELETE CASCADE,
    vendor_id TEXT NOT NULL REFERENCES vendors(id) ON DELETE CASCADE,
    PRIMARY KEY (item_id, vendor_id)
);

CREATE TABLE IF NOT EXISTS item_tasks (
    id             TEXT PRIMARY KEY,
    item_id        TEXT NOT NULL REFERENCES property_items(id) ON DELETE CASCADE,
    name           TEXT NOT NULL,
    interval       TEXT NOT NULL,
    last_completed TEXT,
    next_due       TEXT NOT NULL,
    notes          TEXT
);
CREATE INDEX IF NOT EXISTS item_tasks_item_idx ON item_tasks (item_id);
CREATE INDEX IF NOT EXISTS item_tasks_next_due_idx ON item_tasks (next_due);

CREATE TABLE IF NOT EXISTS doc_templates (
    id           TEXT PRIMARY KEY,
    name         TEXT NOT NULL,
    description  TEXT,
    state        TEXT,
    county       TEXT,
    city         TEXT,
    updated_by   TEXT,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS doc_template_sections (
    id          TEXT PRIMARY KEY,
    template_id TEXT NOT NULL REFERENCES doc_templates(id) ON DELETE CASCADE,
    position    INTEGER NOT NULL DEFAULT 0,
    title       TEXT NOT NULL,
    body        TEXT NOT NULL DEFAULT '',
    rcw_ref     TEXT,
    rcw_summary TEXT,
    is_required BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE INDEX IF NOT EXISTS doc_template_sections_tmpl_idx ON doc_template_sections (template_id, position);
"""


def _get_pool() -> psycopg2.pool.ThreadedConnectionPool:
    global _pool
    if _pool is None:
        url = os.environ.get("DATABASE_URL")
        if not url:
            raise RuntimeError(
                "DATABASE_URL is not set. Add it to your .env file or Railway environment."
            )
        _pool = psycopg2.pool.ThreadedConnectionPool(
            1, 10, url,
            cursor_factory=psycopg2.extras.RealDictCursor,
        )
    return _pool


@contextmanager
def get_conn():
    """Yield a connection from the pool; commit on success, rollback on error."""
    pool = _get_pool()
    conn = pool.getconn()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        pool.putconn(conn)


def init_schema() -> None:
    """Create tables if they don't exist. Safe to call on every startup."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            # Rename legacy tables before schema creation
            cur.execute("""
                DO $$ BEGIN
                  IF EXISTS (SELECT FROM pg_tables WHERE schemaname='public' AND tablename='appliances') THEN
                    ALTER TABLE appliances RENAME TO property_items;
                  END IF;
                END $$
            """)
            cur.execute("""
                DO $$ BEGIN
                  IF EXISTS (SELECT FROM pg_tables WHERE schemaname='public' AND tablename='appliance_service') THEN
                    ALTER TABLE appliance_service RENAME TO item_service;
                  END IF;
                END $$
            """)
            cur.execute("""
                DO $$ BEGIN
                  IF EXISTS (
                    SELECT FROM information_schema.columns
                    WHERE table_name='item_service' AND column_name='appliance_id'
                  ) THEN
                    ALTER TABLE item_service RENAME COLUMN appliance_id TO item_id;
                  END IF;
                END $$
            """)
            cur.execute(_SCHEMA)
            # Migration: add columns added after initial deploy
            for col in ("city", "state", "zip", "lease_start", "lease_end", "lease_type"):
                cur.execute(
                    f"ALTER TABLE properties ADD COLUMN IF NOT EXISTS {col} TEXT"
                )
            cur.execute(
                "ALTER TABLE properties ADD COLUMN IF NOT EXISTS security_deposit NUMERIC(10,2)"
            )
            cur.execute(
                "ALTER TABLE audit_log ADD COLUMN IF NOT EXISTS username TEXT"
            )
            cur.execute(
                "ALTER TABLE property_items ADD COLUMN IF NOT EXISTS cost NUMERIC(10,2)"
            )
            cur.execute(
                "ALTER TABLE property_items ADD COLUMN IF NOT EXISTS type TEXT"
            )
            cur.execute(
                "ALTER TABLE properties ADD COLUMN IF NOT EXISTS shell_id TEXT"
            )
            cur.execute(
                "ALTER TABLE public_forms ADD COLUMN IF NOT EXISTS filename TEXT"
            )
            cur.execute(
                "ALTER TABLE properties ADD COLUMN IF NOT EXISTS annual_property_tax NUMERIC(10,2)"
            )
            cur.execute(
                "ALTER TABLE properties ADD COLUMN IF NOT EXISTS monthly_hoa NUMERIC(10,2)"
            )
            cur.execute(
                "ALTER TABLE properties ADD COLUMN IF NOT EXISTS parcel_number TEXT"
            )
            cur.execute(
                "ALTER TABLE properties ADD COLUMN IF NOT EXISTS assessed_land_value NUMERIC(14,2)"
            )
            cur.execute(
                "ALTER TABLE properties ADD COLUMN IF NOT EXISTS assessed_improvement_value NUMERIC(14,2)"
            )
            cur.execute(
                "ALTER TABLE properties ADD COLUMN IF NOT EXISTS assessed_taxable_value NUMERIC(14,2)"
            )
            cur.execute(
                "ALTER TABLE properties ADD COLUMN IF NOT EXISTS land_acres NUMERIC(10,4)"
            )
            cur.execute(
                "ALTER TABLE properties ADD COLUMN IF NOT EXISTS listing_url TEXT"
            )
            cur.execute(
                "ALTER TABLE properties ADD COLUMN IF NOT EXISTS qr_code TEXT"
            )
            # Migrate legacy rent_payments rows into rent_payment_entries.
            # Uses a deterministic ID prefix so the INSERT is idempotent.
            cur.execute("""
                INSERT INTO rent_payment_entries
                    (id, property_number, year, month, amount, date_received, format, late, notes)
                SELECT
                    'legacy_' || property_number || '_' || year || '_' || month,
                    property_number, year, month, amount, date_received, format, late, NULL
                FROM rent_payments
                ON CONFLICT (id) DO NOTHING
            """)

            # ----------------------------------------------------------------
            # FK constraint migrations — idempotent, cleans orphans first so
            # they never fail on existing production data.
            # ----------------------------------------------------------------

            # properties.shell_id → shells.id  (SET NULL so deleting a shell
            # just unassigns its properties rather than deleting them)
            cur.execute("""
                DO $$ BEGIN
                  IF NOT EXISTS (
                    SELECT FROM pg_constraint
                    WHERE conname = 'fk_properties_shell'
                  ) THEN
                    UPDATE properties SET shell_id = NULL
                      WHERE shell_id IS NOT NULL
                        AND shell_id NOT IN (SELECT id FROM shells);
                    ALTER TABLE properties
                      ADD CONSTRAINT fk_properties_shell
                      FOREIGN KEY (shell_id) REFERENCES shells(id) ON DELETE SET NULL;
                  END IF;
                END $$
            """)

            # tenants → properties
            cur.execute("""
                DO $$ BEGIN
                  IF NOT EXISTS (
                    SELECT FROM pg_constraint
                    WHERE conname = 'fk_tenants_property'
                  ) THEN
                    DELETE FROM tenants
                      WHERE property_number NOT IN (SELECT number FROM properties);
                    ALTER TABLE tenants
                      ADD CONSTRAINT fk_tenants_property
                      FOREIGN KEY (property_number) REFERENCES properties(number) ON DELETE CASCADE;
                  END IF;
                END $$
            """)

            # rent_payments → properties
            cur.execute("""
                DO $$ BEGIN
                  IF NOT EXISTS (
                    SELECT FROM pg_constraint
                    WHERE conname = 'fk_rent_payments_property'
                  ) THEN
                    DELETE FROM rent_payments
                      WHERE property_number NOT IN (SELECT number FROM properties);
                    ALTER TABLE rent_payments
                      ADD CONSTRAINT fk_rent_payments_property
                      FOREIGN KEY (property_number) REFERENCES properties(number) ON DELETE CASCADE;
                  END IF;
                END $$
            """)

            # rent_history → properties
            cur.execute("""
                DO $$ BEGIN
                  IF NOT EXISTS (
                    SELECT FROM pg_constraint
                    WHERE conname = 'fk_rent_history_property'
                  ) THEN
                    DELETE FROM rent_history
                      WHERE property_number NOT IN (SELECT number FROM properties);
                    ALTER TABLE rent_history
                      ADD CONSTRAINT fk_rent_history_property
                      FOREIGN KEY (property_number) REFERENCES properties(number) ON DELETE CASCADE;
                  END IF;
                END $$
            """)

            # mortgages → properties
            cur.execute("""
                DO $$ BEGIN
                  IF NOT EXISTS (
                    SELECT FROM pg_constraint
                    WHERE conname = 'fk_mortgages_property'
                  ) THEN
                    DELETE FROM mortgages
                      WHERE property_number NOT IN (SELECT number FROM properties);
                    ALTER TABLE mortgages
                      ADD CONSTRAINT fk_mortgages_property
                      FOREIGN KEY (property_number) REFERENCES properties(number) ON DELETE CASCADE;
                  END IF;
                END $$
            """)

            # vacancy_periods → properties
            cur.execute("""
                DO $$ BEGIN
                  IF NOT EXISTS (
                    SELECT FROM pg_constraint
                    WHERE conname = 'fk_vacancy_periods_property'
                  ) THEN
                    DELETE FROM vacancy_periods
                      WHERE property_number NOT IN (SELECT number FROM properties);
                    ALTER TABLE vacancy_periods
                      ADD CONSTRAINT fk_vacancy_periods_property
                      FOREIGN KEY (property_number) REFERENCES properties(number) ON DELETE CASCADE;
                  END IF;
                END $$
            """)

            # property_items → properties
            cur.execute("""
                DO $$ BEGIN
                  IF NOT EXISTS (
                    SELECT FROM pg_constraint
                    WHERE conname = 'fk_property_items_property'
                  ) THEN
                    DELETE FROM property_items
                      WHERE property_number NOT IN (SELECT number FROM properties);
                    ALTER TABLE property_items
                      ADD CONSTRAINT fk_property_items_property
                      FOREIGN KEY (property_number) REFERENCES properties(number) ON DELETE CASCADE;
                  END IF;
                END $$
            """)

            # property_vendors → properties  (vendor side already has CASCADE)
            cur.execute("""
                DO $$ BEGIN
                  IF NOT EXISTS (
                    SELECT FROM pg_constraint
                    WHERE conname = 'fk_property_vendors_property'
                  ) THEN
                    DELETE FROM property_vendors
                      WHERE property_number NOT IN (SELECT number FROM properties);
                    ALTER TABLE property_vendors
                      ADD CONSTRAINT fk_property_vendors_property
                      FOREIGN KEY (property_number) REFERENCES properties(number) ON DELETE CASCADE;
                  END IF;
                END $$
            """)

            # receipts.item_id → property_items  (nullable; SET NULL so deleting
            # an item keeps the receipt, just unlinks it)
            cur.execute(
                "ALTER TABLE receipts ADD COLUMN IF NOT EXISTS item_id TEXT"
            )
            cur.execute("""
                DO $$ BEGIN
                  IF NOT EXISTS (
                    SELECT FROM pg_constraint
                    WHERE conname = 'fk_receipts_item'
                  ) THEN
                    UPDATE receipts SET item_id = NULL
                      WHERE item_id IS NOT NULL
                        AND item_id NOT IN (SELECT id FROM property_items);
                    ALTER TABLE receipts
                      ADD CONSTRAINT fk_receipts_item
                      FOREIGN KEY (item_id) REFERENCES property_items(id) ON DELETE SET NULL;
                  END IF;
                END $$
            """)

            cur.execute(
                "ALTER TABLE item_tasks ADD COLUMN IF NOT EXISTS start_from TEXT"
            )
            cur.execute(
                "ALTER TABLE properties ADD COLUMN IF NOT EXISTS lat NUMERIC(9,6)"
            )
            cur.execute(
                "ALTER TABLE properties ADD COLUMN IF NOT EXISTS lng NUMERIC(9,6)"
            )
            cur.execute(
                "ALTER TABLE properties ADD COLUMN IF NOT EXISTS assessor_changed_at TIMESTAMPTZ"
            )
            cur.execute(
                "ALTER TABLE properties ADD COLUMN IF NOT EXISTS county TEXT"
            )
            cur.execute(
                "ALTER TABLE doc_templates ADD COLUMN IF NOT EXISTS updated_by TEXT"
            )
            cur.execute(
                "ALTER TABLE doc_templates ADD COLUMN IF NOT EXISTS state TEXT"
            )
            cur.execute(
                "ALTER TABLE doc_templates ADD COLUMN IF NOT EXISTS county TEXT"
            )
            cur.execute(
                "ALTER TABLE doc_templates ADD COLUMN IF NOT EXISTS city TEXT"
            )
            # Migrate existing jurisdiction value into state, then drop the column
            cur.execute("""
                DO $$ BEGIN
                  IF EXISTS (
                    SELECT FROM information_schema.columns
                    WHERE table_name='doc_templates' AND column_name='jurisdiction'
                  ) THEN
                    UPDATE doc_templates SET state = jurisdiction WHERE state IS NULL;
                    ALTER TABLE doc_templates DROP COLUMN jurisdiction;
                  END IF;
                END $$
            """)
