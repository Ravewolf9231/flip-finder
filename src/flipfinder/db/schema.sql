-- Flip Finder schema, version 1.
--
-- Conventions
--   * Money is stored as INTEGER cents. Never REAL: floats drift, and tax records must add up.
--   * Percentages are INTEGER basis points (1 bp = 0.01%), so 13.6% is 1360.
--   * Timestamps are ISO-8601 TEXT in UTC ('2026-12-04T18:30:00Z'); dates are 'YYYY-MM-DD'.
--   * Booleans are INTEGER 0/1 with a CHECK.

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS schema_version (
    version     INTEGER NOT NULL,
    applied_at  TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

-- ---------------------------------------------------------------------------
-- Reference data
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS platforms (
    id              INTEGER PRIMARY KEY,
    code            TEXT NOT NULL UNIQUE,           -- 'ebay', 'poshmark', ...
    name            TEXT NOT NULL,
    -- How listings get in: an official API, manual import, or a browser extension
    -- that forwards listings you have loaded yourself. No scraping.
    ingest_method   TEXT NOT NULL CHECK (ingest_method IN ('api', 'manual', 'extension')),
    -- 1 if the buyer pays the platform for a prepaid label (Poshmark), so you pay nothing to ship.
    buyer_pays_label        INTEGER NOT NULL DEFAULT 0 CHECK (buyer_pays_label IN (0, 1)),
    -- 1 if buying several items from one seller usually ships as one package for one fee.
    bundles_ship_once       INTEGER NOT NULL DEFAULT 0 CHECK (bundles_ship_once IN (0, 1))
);

-- One row per fee component per price tier. A sale's fees are the sum of one
-- matching tier for each fee_kind. Tiers are chosen by item sale price:
-- min_price_cents <= price < max_price_cents (NULL max = no upper bound).
-- When rates change, close the old rows with effective_to and add new ones,
-- so old sales still compute with the fees that applied at the time.
CREATE TABLE IF NOT EXISTS fee_schedules (
    id                    INTEGER PRIMARY KEY,
    platform_id           INTEGER NOT NULL REFERENCES platforms(id),
    fee_kind              TEXT    NOT NULL CHECK (fee_kind IN ('commission', 'payment_processing', 'per_order')),
    effective_from        TEXT    NOT NULL,         -- 'YYYY-MM-DD', inclusive
    effective_to          TEXT,                     -- 'YYYY-MM-DD', exclusive; NULL = current
    min_price_cents       INTEGER NOT NULL DEFAULT 0 CHECK (min_price_cents >= 0),
    max_price_cents       INTEGER CHECK (max_price_cents IS NULL OR max_price_cents > min_price_cents),
    percent_bps           INTEGER NOT NULL DEFAULT 0 CHECK (percent_bps BETWEEN 0 AND 10000),
    fixed_cents           INTEGER NOT NULL DEFAULT 0 CHECK (fixed_cents >= 0),
    applies_to_shipping   INTEGER NOT NULL DEFAULT 1 CHECK (applies_to_shipping IN (0, 1)),
    applies_to_tax        INTEGER NOT NULL DEFAULT 0 CHECK (applies_to_tax IN (0, 1)),
    source_note           TEXT,                     -- where the rate came from
    verified_on           TEXT                      -- NULL = never checked against the platform's site
);
CREATE INDEX IF NOT EXISTS idx_fee_schedules_lookup
    ON fee_schedules (platform_id, fee_kind, effective_from);

CREATE TABLE IF NOT EXISTS brands (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL UNIQUE COLLATE NOCASE,   -- canonical: 'Carhartt WIP'
    tier        TEXT CHECK (tier IN ('budget', 'mid', 'premium', 'luxury', 'unknown')),
    notes       TEXT
);

-- Spellings seen in titles that map to a brand: 'carhartt', 'carhart', 'cwip'.
CREATE TABLE IF NOT EXISTS brand_aliases (
    alias       TEXT    NOT NULL PRIMARY KEY COLLATE NOCASE,
    brand_id    INTEGER NOT NULL REFERENCES brands(id) ON DELETE CASCADE
);

-- Named models within a brand ('Detroit', '501', 'Retro-X'). Velocity and comps
-- group by model when one is recognized, otherwise by brand + item type.
-- aliases is a '|'-separated list of spellings: 'retro x|retro-x|retrox'.
CREATE TABLE IF NOT EXISTS brand_models (
    id          INTEGER PRIMARY KEY,
    brand_id    INTEGER NOT NULL REFERENCES brands(id) ON DELETE CASCADE,
    name        TEXT    NOT NULL,
    aliases     TEXT    NOT NULL,
    UNIQUE (brand_id, name)
);

-- Ounces, packed, used by the shipping estimator when a listing gives no weight.
CREATE TABLE IF NOT EXISTS item_weights (
    item_type   TEXT    PRIMARY KEY,
    ounces      INTEGER NOT NULL CHECK (ounces > 0)
);

-- Flat label estimates by service and weight band. Refine with real rates over time.
CREATE TABLE IF NOT EXISTS shipping_rates (
    id          INTEGER PRIMARY KEY,
    service     TEXT    NOT NULL,              -- 'usps_ground_advantage'
    max_ounces  INTEGER NOT NULL CHECK (max_ounces > 0),
    rate_cents  INTEGER NOT NULL CHECK (rate_cents >= 0),
    verified_on TEXT,
    UNIQUE (service, max_ounces)
);

-- ---------------------------------------------------------------------------
-- Market data (what's for sale, what sold, and how prices move)
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS listings (
    id                      INTEGER PRIMARY KEY,
    platform_id             INTEGER NOT NULL REFERENCES platforms(id),
    external_id             TEXT    NOT NULL,          -- the platform's own listing id
    url                     TEXT,
    title                   TEXT    NOT NULL,
    -- Parsed fields (filled by the item matcher; NULL until parsed)
    brand_id                INTEGER REFERENCES brands(id),
    item_type               TEXT,                      -- 'jacket', 'jeans', ...
    size                    TEXT,
    condition               TEXT CHECK (condition IN ('new_with_tags', 'new', 'like_new', 'good', 'fair', 'poor')),
    -- Current ask, as of last_seen_at
    price_cents             INTEGER NOT NULL CHECK (price_cents >= 0),
    shipping_cents          INTEGER CHECK (shipping_cents >= 0),   -- NULL = unknown
    currency                TEXT    NOT NULL DEFAULT 'USD',
    -- Seller and risk inputs
    seller_name             TEXT,
    seller_feedback_count   INTEGER,
    seller_rating_bps       INTEGER,                   -- 9950 = 99.5% positive
    location                TEXT,
    local_pickup            INTEGER NOT NULL DEFAULT 0 CHECK (local_pickup IN (0, 1)),
    has_tag_photo           INTEGER CHECK (has_tag_photo IN (0, 1)),
    image_url               TEXT,
    image_hash              TEXT,                      -- perceptual hash, for cross-platform duplicates
    dup_group               INTEGER,                   -- listings showing the same item share this id
    model_key               TEXT,                      -- 'carhartt-wip:detroit' or 'carhartt-wip:jacket'
    title_tokens            TEXT,                      -- distinctive words, space-separated, for comp matching
    -- Lifecycle
    status                  TEXT NOT NULL DEFAULT 'active'
                            CHECK (status IN ('active', 'gone', 'sold', 'purchased', 'ignored')),
    first_seen_at           TEXT NOT NULL,
    last_seen_at            TEXT NOT NULL,
    gone_at                 TEXT,                      -- when it disappeared from search results
    raw_json                TEXT CHECK (raw_json IS NULL OR json_valid(raw_json)),
    UNIQUE (platform_id, external_id)
);
CREATE INDEX IF NOT EXISTS idx_listings_status     ON listings (status, last_seen_at);
CREATE INDEX IF NOT EXISTS idx_listings_brand_type ON listings (brand_id, item_type, size);
CREATE INDEX IF NOT EXISTS idx_listings_image_hash ON listings (image_hash);
CREATE INDEX IF NOT EXISTS idx_listings_model      ON listings (model_key, status);
CREATE INDEX IF NOT EXISTS idx_listings_dup_group  ON listings (dup_group);

-- Price history. Insert a row every time a listing is observed, even if nothing
-- changed: gaps between snapshots are how "disappeared, probably sold" is detected.
CREATE TABLE IF NOT EXISTS listing_snapshots (
    id              INTEGER PRIMARY KEY,
    listing_id      INTEGER NOT NULL REFERENCES listings(id) ON DELETE CASCADE,
    captured_at     TEXT    NOT NULL,
    price_cents     INTEGER NOT NULL CHECK (price_cents >= 0),
    shipping_cents  INTEGER CHECK (shipping_cents >= 0),
    is_active       INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    UNIQUE (listing_id, captured_at)
);
CREATE INDEX IF NOT EXISTS idx_snapshots_time ON listing_snapshots (captured_at);

-- Every search the app runs. A run is 'complete' when it returned fewer results
-- than the page limit, meaning nothing was cut off. Only complete runs can prove
-- a listing disappeared.
CREATE TABLE IF NOT EXISTS search_runs (
    id              INTEGER PRIMARY KEY,
    query_key       TEXT    NOT NULL,          -- 'search:12' for saved search 12
    platform_id     INTEGER NOT NULL REFERENCES platforms(id),
    ran_at          TEXT    NOT NULL,
    result_count    INTEGER NOT NULL,
    complete        INTEGER NOT NULL CHECK (complete IN (0, 1))
);
CREATE INDEX IF NOT EXISTS idx_search_runs ON search_runs (query_key, platform_id, ran_at);

CREATE TABLE IF NOT EXISTS listing_search_hits (
    search_run_id   INTEGER NOT NULL REFERENCES search_runs(id) ON DELETE CASCADE,
    listing_id      INTEGER NOT NULL REFERENCES listings(id) ON DELETE CASCADE,
    PRIMARY KEY (search_run_id, listing_id)
);
CREATE INDEX IF NOT EXISTS idx_hits_listing ON listing_search_hits (listing_id);

-- Latest computed score for each listing. Rebuilt whenever comps or fees change.
CREATE TABLE IF NOT EXISTS listing_evaluations (
    listing_id              INTEGER PRIMARY KEY REFERENCES listings(id) ON DELETE CASCADE,
    evaluated_at            TEXT    NOT NULL,
    sell_platform           TEXT    NOT NULL,
    expected_sale_cents     INTEGER,
    median_cents            INTEGER,
    comp_count              INTEGER NOT NULL,
    confidence_bps          INTEGER NOT NULL,
    days_to_sell            REAL,
    sell_through_bps        INTEGER,
    inbound_cost_cents      INTEGER,
    profit_cents            INTEGER,
    roi_bps                 INTEGER,
    flip_score              INTEGER NOT NULL,
    flags_json              TEXT    NOT NULL DEFAULT '[]' CHECK (json_valid(flags_json)),
    warnings_json           TEXT    NOT NULL DEFAULT '[]' CHECK (json_valid(warnings_json))
);
CREATE INDEX IF NOT EXISTS idx_evaluations_score ON listing_evaluations (flip_score);

CREATE TABLE IF NOT EXISTS sold_comps (
    id                  INTEGER PRIMARY KEY,
    platform_id         INTEGER NOT NULL REFERENCES platforms(id),
    external_id         TEXT,                          -- NULL for hand-entered comps
    title               TEXT NOT NULL,
    brand_id            INTEGER REFERENCES brands(id),
    item_type           TEXT,
    size                TEXT,
    condition           TEXT CHECK (condition IN ('new_with_tags', 'new', 'like_new', 'good', 'fair', 'poor')),
    sold_price_cents    INTEGER NOT NULL CHECK (sold_price_cents >= 0),
    shipping_cents      INTEGER CHECK (shipping_cents >= 0),
    listed_at           TEXT,                          -- for days-to-sell, when known
    sold_at             TEXT NOT NULL,
    -- How much to trust it: confirmed sale data beats an inferred disappearance.
    source              TEXT NOT NULL CHECK (source IN ('api', 'manual', 'terapeak', 'inferred')),
    listing_id          INTEGER REFERENCES listings(id) ON DELETE SET NULL,
    model_key           TEXT,
    title_tokens        TEXT,
    UNIQUE (platform_id, external_id)
);
CREATE INDEX IF NOT EXISTS idx_comps_match ON sold_comps (brand_id, item_type, size, sold_at);
CREATE INDEX IF NOT EXISTS idx_comps_model ON sold_comps (model_key, sold_at);

-- ---------------------------------------------------------------------------
-- Your inventory and books (the flip tracker; also your tax records)
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS purchases (
    id                      INTEGER PRIMARY KEY,
    listing_id              INTEGER REFERENCES listings(id) ON DELETE SET NULL,
    platform_id             INTEGER REFERENCES platforms(id),   -- NULL for thrift stores, yard sales
    source_note             TEXT,                               -- 'Goodwill, Route 30'
    title                   TEXT NOT NULL,
    brand_id                INTEGER REFERENCES brands(id),
    item_type               TEXT,
    size                    TEXT,
    purchased_at            TEXT    NOT NULL,
    price_cents             INTEGER NOT NULL CHECK (price_cents >= 0),
    inbound_shipping_cents  INTEGER NOT NULL DEFAULT 0 CHECK (inbound_shipping_cents >= 0),
    tax_paid_cents          INTEGER NOT NULL DEFAULT 0 CHECK (tax_paid_cents >= 0),
    other_cost_cents        INTEGER NOT NULL DEFAULT 0 CHECK (other_cost_cents >= 0),  -- cleaning, repairs
    -- The prediction at the time of purchase, to check later whether the model was right.
    predicted_sale_cents    INTEGER,
    predicted_profit_cents  INTEGER,
    flip_score              INTEGER CHECK (flip_score BETWEEN 0 AND 100),
    status                  TEXT NOT NULL DEFAULT 'in_hand'
                            CHECK (status IN ('in_transit', 'in_hand', 'listed', 'sold', 'returned', 'written_off', 'kept')),
    notes                   TEXT
);
CREATE INDEX IF NOT EXISTS idx_purchases_date ON purchases (purchased_at);

CREATE TABLE IF NOT EXISTS purchase_photos (
    id              INTEGER PRIMARY KEY,
    purchase_id     INTEGER NOT NULL REFERENCES purchases(id) ON DELETE CASCADE,
    path            TEXT    NOT NULL,                  -- relative to the app's photo folder
    caption         TEXT,
    taken_at        TEXT
);

-- Where an item you own is listed for sale. One purchase, many cross-listings.
CREATE TABLE IF NOT EXISTS item_listings (
    id                  INTEGER PRIMARY KEY,
    purchase_id         INTEGER NOT NULL REFERENCES purchases(id) ON DELETE CASCADE,
    platform_id         INTEGER NOT NULL REFERENCES platforms(id),
    url                 TEXT,
    list_price_cents    INTEGER NOT NULL CHECK (list_price_cents >= 0),
    listed_at           TEXT    NOT NULL,
    ended_at            TEXT,
    UNIQUE (purchase_id, platform_id, listed_at)
);

-- One sale per purchase. Record actual fees from the platform's payout, not estimates.
CREATE TABLE IF NOT EXISTS sales (
    id                          INTEGER PRIMARY KEY,
    purchase_id                 INTEGER NOT NULL UNIQUE REFERENCES purchases(id) ON DELETE RESTRICT,
    platform_id                 INTEGER REFERENCES platforms(id),   -- NULL for in-person sales
    sold_at                     TEXT    NOT NULL,
    sale_price_cents            INTEGER NOT NULL CHECK (sale_price_cents >= 0),
    shipping_charged_cents      INTEGER NOT NULL DEFAULT 0 CHECK (shipping_charged_cents >= 0),
    platform_fees_cents         INTEGER NOT NULL DEFAULT 0 CHECK (platform_fees_cents >= 0),
    shipping_label_cents        INTEGER NOT NULL DEFAULT 0 CHECK (shipping_label_cents >= 0),
    supplies_cents              INTEGER NOT NULL DEFAULT 0 CHECK (supplies_cents >= 0),
    -- Tax the marketplace collected and remitted for you. Kept for your records;
    -- it is not your revenue and is excluded from profit.
    marketplace_tax_cents       INTEGER NOT NULL DEFAULT 0 CHECK (marketplace_tax_cents >= 0),
    -- Tax you collected yourself (e.g. in-person sales) and may owe to the state.
    self_collected_tax_cents    INTEGER NOT NULL DEFAULT 0 CHECK (self_collected_tax_cents >= 0),
    refund_cents                INTEGER NOT NULL DEFAULT 0 CHECK (refund_cents >= 0),
    notes                       TEXT
);
CREATE INDEX IF NOT EXISTS idx_sales_date ON sales (sold_at);

-- ---------------------------------------------------------------------------
-- Deals and promotions
-- ---------------------------------------------------------------------------

-- Each deal is a rule: a scope (who it applies to), a type, and type-specific params.
-- params_json by rule_type (amounts in cents, rates in bps):
--   percent_off              {"percent_bps": 2000}
--   amount_off               {"amount_cents": 1000, "min_subtotal_cents": 0}
--   quantity_discount        {"min_qty": 2, "percent_bps": 1000}
--   spend_threshold          {"threshold_cents": 7500, "amount_cents": 1500}
--   bundle_price             {"qty": 3, "price_cents": 4000}
--   bogo                     {"buy_qty": 1, "get_qty": 1, "percent_bps": 5000}
--   free_shipping_threshold  {"threshold_cents": 5000}
CREATE TABLE IF NOT EXISTS deal_rules (
    id              INTEGER PRIMARY KEY,
    name            TEXT NOT NULL,
    platform_id     INTEGER REFERENCES platforms(id),
    scope           TEXT NOT NULL CHECK (scope IN ('listing', 'seller', 'store', 'platform')),
    scope_ref       TEXT,                    -- listing external_id, seller name, or store name
    rule_type       TEXT NOT NULL CHECK (rule_type IN (
                        'percent_off', 'amount_off', 'quantity_discount', 'spend_threshold',
                        'bundle_price', 'bogo', 'free_shipping_threshold')),
    params_json     TEXT NOT NULL CHECK (json_valid(params_json)),
    promo_code      TEXT,                    -- NULL = applies automatically
    stackable       INTEGER NOT NULL DEFAULT 0 CHECK (stackable IN (0, 1)),
    priority        INTEGER NOT NULL DEFAULT 100,   -- lower applies first
    starts_at       TEXT,
    ends_at         TEXT,
    active          INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    CHECK (scope = 'platform' OR scope_ref IS NOT NULL)
);

-- ---------------------------------------------------------------------------
-- Saved searches, alerts, settings
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS saved_searches (
    id                  INTEGER PRIMARY KEY,
    name                TEXT NOT NULL,
    platform_id         INTEGER REFERENCES platforms(id),   -- NULL = every source
    query               TEXT NOT NULL,
    filters_json        TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(filters_json)),
    max_price_cents     INTEGER,
    min_profit_cents    INTEGER,
    min_flip_score      INTEGER CHECK (min_flip_score BETWEEN 0 AND 100),
    active              INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    created_at          TEXT NOT NULL,
    last_run_at         TEXT
);

-- One row per alert sent, so the same listing never pings twice.
CREATE TABLE IF NOT EXISTS alerts_sent (
    saved_search_id     INTEGER NOT NULL REFERENCES saved_searches(id) ON DELETE CASCADE,
    listing_id          INTEGER NOT NULL REFERENCES listings(id) ON DELETE CASCADE,
    sent_at             TEXT    NOT NULL,
    PRIMARY KEY (saved_search_id, listing_id)
);

-- Key/value app settings: quiet hours, default shipping estimates, home ZIP, etc.
CREATE TABLE IF NOT EXISTS settings (
    key     TEXT PRIMARY KEY,
    value   TEXT NOT NULL
);

-- ---------------------------------------------------------------------------
-- Reporting views
-- ---------------------------------------------------------------------------

-- Per-item profit and loss. Unsold items show NULL profit.
CREATE VIEW IF NOT EXISTS v_flip_pnl AS
SELECT
    p.id                                                        AS purchase_id,
    p.title,
    p.purchased_at,
    s.sold_at,
    CAST(julianday(s.sold_at) - julianday(p.purchased_at) AS INTEGER) AS days_held,
    p.price_cents + p.inbound_shipping_cents + p.tax_paid_cents + p.other_cost_cents
                                                                AS cost_basis_cents,
    s.sale_price_cents + s.shipping_charged_cents - s.refund_cents
                                                                AS gross_revenue_cents,
    s.platform_fees_cents + s.shipping_label_cents + s.supplies_cents
                                                                AS selling_costs_cents,
    CASE WHEN s.id IS NULL THEN NULL ELSE
        (s.sale_price_cents + s.shipping_charged_cents - s.refund_cents)
      - (s.platform_fees_cents + s.shipping_label_cents + s.supplies_cents)
      - (p.price_cents + p.inbound_shipping_cents + p.tax_paid_cents + p.other_cost_cents)
    END                                                         AS net_profit_cents,
    p.predicted_profit_cents,
    p.status
FROM purchases p
LEFT JOIN sales s ON s.purchase_id = p.id;

-- Monthly totals by sale month, for the dashboard and the tax export.
CREATE VIEW IF NOT EXISTS v_monthly_totals AS
SELECT
    substr(sold_at, 1, 7)           AS month,
    COUNT(*)                        AS items_sold,
    SUM(gross_revenue_cents)        AS gross_revenue_cents,
    SUM(selling_costs_cents)        AS selling_costs_cents,
    SUM(cost_basis_cents)           AS cost_of_goods_cents,
    SUM(net_profit_cents)           AS net_profit_cents,
    ROUND(AVG(days_held), 1)        AS avg_days_held
FROM v_flip_pnl
WHERE sold_at IS NOT NULL
GROUP BY month;
