-- Version 2: selling. Listing drafts, photo roles, price history and
-- view/like stats for your own listings, eBay listing ids.
BEGIN;

ALTER TABLE purchase_photos ADD COLUMN kind TEXT NOT NULL DEFAULT 'item'
    CHECK (kind IN ('item', 'tag', 'flaw', 'measurement', 'detail'));
ALTER TABLE purchase_photos ADD COLUMN sort_order INTEGER NOT NULL DEFAULT 0;

-- One draft per item per platform: the same jacket can have an eBay draft and a Poshmark draft.
CREATE TABLE IF NOT EXISTS listing_drafts (
    id                  INTEGER PRIMARY KEY,
    purchase_id         INTEGER NOT NULL REFERENCES purchases(id) ON DELETE CASCADE,
    platform_id         INTEGER NOT NULL REFERENCES platforms(id),
    title               TEXT    NOT NULL DEFAULT '',
    description         TEXT    NOT NULL DEFAULT '',
    price_cents         INTEGER CHECK (price_cents IS NULL OR price_cents >= 0),
    accepts_offers      INTEGER NOT NULL DEFAULT 1 CHECK (accepts_offers IN (0, 1)),
    free_shipping       INTEGER NOT NULL DEFAULT 0 CHECK (free_shipping IN (0, 1)),
    brand               TEXT,
    size                TEXT,
    color               TEXT,
    department          TEXT,
    condition           TEXT CHECK (condition IN ('new_with_tags', 'new', 'like_new', 'good', 'fair', 'poor')),
    item_type           TEXT,
    measurements_json   TEXT    NOT NULL DEFAULT '{}' CHECK (json_valid(measurements_json)),
    photo_ids_json      TEXT    NOT NULL DEFAULT '[]' CHECK (json_valid(photo_ids_json)),
    ebay_category_id    TEXT,
    aspects_json        TEXT    NOT NULL DEFAULT '{}' CHECK (json_valid(aspects_json)),
    status              TEXT    NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'listed')),
    created_at          TEXT    NOT NULL,
    updated_at          TEXT    NOT NULL,
    UNIQUE (purchase_id, platform_id)
);

ALTER TABLE item_listings ADD COLUMN draft_id INTEGER REFERENCES listing_drafts(id) ON DELETE SET NULL;
ALTER TABLE item_listings ADD COLUMN external_id TEXT;   -- the platform's listing id (eBay item number)
ALTER TABLE item_listings ADD COLUMN offer_id TEXT;      -- eBay offer id, used to change price or end the listing

-- Every price change on your own listings, to learn which drops led to sales.
CREATE TABLE IF NOT EXISTS item_listing_prices (
    id                  INTEGER PRIMARY KEY,
    item_listing_id     INTEGER NOT NULL REFERENCES item_listings(id) ON DELETE CASCADE,
    changed_at          TEXT    NOT NULL,
    price_cents         INTEGER NOT NULL CHECK (price_cents >= 0)
);

-- Attention your listing gets. Totals as of captured_at (not daily increments).
-- impressions: times shown in search (eBay reports this); views: listing page visits;
-- likes: likes, hearts, or watchers; offers: offers received.
CREATE TABLE IF NOT EXISTS listing_stats (
    id                  INTEGER PRIMARY KEY,
    item_listing_id     INTEGER NOT NULL REFERENCES item_listings(id) ON DELETE CASCADE,
    captured_at         TEXT    NOT NULL,
    source              TEXT    NOT NULL CHECK (source IN ('manual', 'ebay_api')),
    impressions         INTEGER CHECK (impressions IS NULL OR impressions >= 0),
    views               INTEGER CHECK (views IS NULL OR views >= 0),
    likes               INTEGER CHECK (likes IS NULL OR likes >= 0),
    offers              INTEGER CHECK (offers IS NULL OR offers >= 0)
);
CREATE INDEX IF NOT EXISTS idx_listing_stats ON listing_stats (item_listing_id, captured_at);

INSERT OR IGNORE INTO settings (key, value) VALUES
    ('ebay.location_key', 'flipfinder-home'),
    ('parallel.depop', '1'),          -- search Depop through Parallel when a Parallel key is saved
    ('parallel.max_results', '20'),
    ('goal.weekly_listings', '10'),   -- Today tab: how many items you aim to list each week
    ('ui.theme', 'system'),
    ('ui.font_pt', '10'),
    ('ui.density', 'comfortable');

COMMIT;
