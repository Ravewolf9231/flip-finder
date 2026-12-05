-- Starter data. Safe to run more than once.
--
-- FEE RATES BELOW ARE STARTING POINTS, NOT FACTS. They are approximate public
-- rates and every row has verified_on = NULL. Platforms change fees often and
-- some vary by category (eBay sneakers and handbags differ, for example).
-- Check each platform's current fee page, then fix the row and set verified_on.
-- The app warns when it computes profit with an unverified fee row.

INSERT OR IGNORE INTO platforms (code, name, ingest_method, buyer_pays_label, bundles_ship_once) VALUES
    ('ebay',     'eBay',     'api',    0, 0),
    ('poshmark', 'Poshmark', 'manual', 1, 1),
    ('depop',    'Depop',    'manual', 0, 1),
    ('mercari',  'Mercari',  'manual', 0, 0),
    ('grailed',  'Grailed',  'manual', 0, 0),
    ('vinted',   'Vinted',   'manual', 1, 1),
    ('local',    'Local / in person', 'manual', 0, 1);

-- Only seed fees if the platform has none yet, so your edits are never overwritten.

-- eBay, most categories: a percent of the total (item + shipping + tax) plus a per-order fee.
-- The per-order fee is lower for small orders; this tiers on item price as an approximation.
INSERT INTO fee_schedules
    (platform_id, fee_kind, effective_from, min_price_cents, max_price_cents,
     percent_bps, fixed_cents, applies_to_shipping, applies_to_tax, source_note)
SELECT p.id, v.kind, '2024-01-01', v.lo, v.hi, v.bps, v.fixed, 1, 1,
       'Starter value: eBay final value fee, most categories. Verify.'
FROM platforms p,
     (SELECT 'commission' AS kind, 0 AS lo, 750000 AS hi, 1360 AS bps, 0 AS fixed
      UNION ALL SELECT 'commission', 750000, NULL, 235, 0
      UNION ALL SELECT 'per_order', 0, 1001, 0, 30
      UNION ALL SELECT 'per_order', 1001, NULL, 0, 40) v
WHERE p.code = 'ebay'
  AND NOT EXISTS (SELECT 1 FROM fee_schedules f WHERE f.platform_id = p.id);

-- Poshmark: flat fee under $15, percent at $15 and up. The buyer pays shipping to
-- Poshmark and you get a prepaid label, so shipping is outside the fee base.
INSERT INTO fee_schedules
    (platform_id, fee_kind, effective_from, min_price_cents, max_price_cents,
     percent_bps, fixed_cents, applies_to_shipping, applies_to_tax, source_note)
SELECT p.id, 'commission', '2024-01-01', v.lo, v.hi, v.bps, v.fixed, 0, 0,
       'Starter value: Poshmark US seller fee. Verify.'
FROM platforms p,
     (SELECT 0 AS lo, 1500 AS hi, 0 AS bps, 295 AS fixed
      UNION ALL SELECT 1500, NULL, 2000, 0) v
WHERE p.code = 'poshmark'
  AND NOT EXISTS (SELECT 1 FROM fee_schedules f WHERE f.platform_id = p.id);

-- Depop US: no selling fee, payment processing on the total.
INSERT INTO fee_schedules
    (platform_id, fee_kind, effective_from, min_price_cents, max_price_cents,
     percent_bps, fixed_cents, applies_to_shipping, applies_to_tax, source_note)
SELECT p.id, 'payment_processing', '2024-01-01', 0, NULL, 330, 45, 1, 1,
       'Starter value: Depop US payment processing. Verify.'
FROM platforms p
WHERE p.code = 'depop'
  AND NOT EXISTS (SELECT 1 FROM fee_schedules f WHERE f.platform_id = p.id);

-- Local sales: no platform fees.
INSERT INTO fee_schedules
    (platform_id, fee_kind, effective_from, percent_bps, fixed_cents, source_note, verified_on)
SELECT p.id, 'commission', '2000-01-01', 0, 0, 'No platform fee for in-person sales.', '2000-01-01'
FROM platforms p
WHERE p.code = 'local'
  AND NOT EXISTS (SELECT 1 FROM fee_schedules f WHERE f.platform_id = p.id);

-- Mercari, Grailed and Vinted have no fee rows on purpose: profit for them is
-- refused until you enter current rates, rather than silently assuming zero fees.

INSERT OR IGNORE INTO settings (key, value) VALUES
    ('alerts.quiet_start', '22:00'),
    ('alerts.quiet_end',   '07:00'),
    ('profit.default_supplies_cents', '50'),
    ('sell.platform', 'ebay'),             -- where you plan to resell
    ('sell.charge_shipping', '1'),         -- 1 = buyer pays shipping, 0 = you offer free shipping
    ('tax.purchase_rate_bps', '0'),        -- sales tax you pay when buying; 0 if you buy tax-exempt for resale
    ('comps.lookback_days', '90'),
    ('refresh.hours', '3'),
    ('sell.buyer_tax_bps', '700'),        -- typical buyer sales tax; some platforms charge fees on it
    ('ebay.sandbox', '0');

-- ---------------------------------------------------------------------------
-- Brand dictionary. Add your own brands and spellings in the app; unknown
-- brands still work, they just group by item type and title words.
-- ---------------------------------------------------------------------------
INSERT OR IGNORE INTO brands (name, tier) VALUES
    ('Carhartt', 'mid'), ('Carhartt WIP', 'premium'), ('Patagonia', 'premium'),
    ('The North Face', 'mid'), ('Arc''teryx', 'premium'), ('Levi''s', 'mid'),
    ('Wrangler', 'budget'), ('Lee', 'budget'), ('Ralph Lauren', 'mid'), ('Tommy Hilfiger', 'mid'),
    ('Nike', 'mid'), ('Adidas', 'mid'), ('New Balance', 'mid'), ('Converse', 'budget'), ('Vans', 'budget'),
    ('Dr. Martens', 'mid'), ('Red Wing', 'premium'), ('L.L.Bean', 'mid'), ('Eddie Bauer', 'budget'),
    ('Columbia', 'budget'), ('Filson', 'premium'), ('Pendleton', 'mid'), ('Woolrich', 'mid'),
    ('Barbour', 'premium'), ('Stone Island', 'luxury'), ('Supreme', 'premium'), ('Stussy', 'mid'),
    ('Champion', 'budget'), ('Harley-Davidson', 'mid'), ('Lululemon', 'mid'), ('Free People', 'mid'),
    ('Madewell', 'mid'), ('J.Crew', 'budget'), ('Coach', 'mid'), ('Kate Spade', 'mid'),
    ('Dickies', 'budget'), ('Duluth Trading', 'mid'), ('Orvis', 'mid'), ('Burberry', 'luxury'),
    ('Gucci', 'luxury'), ('Prada', 'luxury'), ('Louis Vuitton', 'luxury'), ('Salomon', 'mid'),
    ('Birkenstock', 'mid'), ('Timberland', 'mid'), ('Brooks Brothers', 'mid'), ('Polo Ralph Lauren', 'mid');

INSERT OR IGNORE INTO brand_aliases (alias, brand_id)
SELECT a.alias, b.id FROM brands b JOIN (
              SELECT 'carhartt' AS alias, 'Carhartt' AS brand UNION ALL SELECT 'carhart', 'Carhartt'
    UNION ALL SELECT 'carhartt wip', 'Carhartt WIP' UNION ALL SELECT 'cwip', 'Carhartt WIP'
    UNION ALL SELECT 'patagonia', 'Patagonia' UNION ALL SELECT 'patagucci', 'Patagonia'
    UNION ALL SELECT 'the north face', 'The North Face' UNION ALL SELECT 'north face', 'The North Face'
    UNION ALL SELECT 'tnf', 'The North Face'
    UNION ALL SELECT 'arcteryx', 'Arc''teryx' UNION ALL SELECT 'arc teryx', 'Arc''teryx'
    UNION ALL SELECT 'levis', 'Levi''s' UNION ALL SELECT 'levi', 'Levi''s' UNION ALL SELECT 'levi strauss', 'Levi''s'
    UNION ALL SELECT 'wrangler', 'Wrangler' UNION ALL SELECT 'lee', 'Lee'
    UNION ALL SELECT 'ralph lauren', 'Ralph Lauren' UNION ALL SELECT 'polo ralph lauren', 'Polo Ralph Lauren'
    UNION ALL SELECT 'polo by ralph lauren', 'Polo Ralph Lauren'
    UNION ALL SELECT 'tommy hilfiger', 'Tommy Hilfiger' UNION ALL SELECT 'tommy', 'Tommy Hilfiger'
    UNION ALL SELECT 'nike', 'Nike' UNION ALL SELECT 'adidas', 'Adidas' UNION ALL SELECT 'new balance', 'New Balance'
    UNION ALL SELECT 'converse', 'Converse' UNION ALL SELECT 'vans', 'Vans'
    UNION ALL SELECT 'dr martens', 'Dr. Martens' UNION ALL SELECT 'doc martens', 'Dr. Martens'
    UNION ALL SELECT 'red wing', 'Red Wing' UNION ALL SELECT 'll bean', 'L.L.Bean' UNION ALL SELECT 'llbean', 'L.L.Bean'
    UNION ALL SELECT 'eddie bauer', 'Eddie Bauer' UNION ALL SELECT 'columbia', 'Columbia'
    UNION ALL SELECT 'filson', 'Filson' UNION ALL SELECT 'pendleton', 'Pendleton' UNION ALL SELECT 'woolrich', 'Woolrich'
    UNION ALL SELECT 'barbour', 'Barbour' UNION ALL SELECT 'stone island', 'Stone Island'
    UNION ALL SELECT 'supreme', 'Supreme' UNION ALL SELECT 'stussy', 'Stussy' UNION ALL SELECT 'champion', 'Champion'
    UNION ALL SELECT 'harley davidson', 'Harley-Davidson' UNION ALL SELECT 'harley', 'Harley-Davidson'
    UNION ALL SELECT 'lululemon', 'Lululemon' UNION ALL SELECT 'lulu lemon', 'Lululemon'
    UNION ALL SELECT 'free people', 'Free People' UNION ALL SELECT 'madewell', 'Madewell'
    UNION ALL SELECT 'j crew', 'J.Crew' UNION ALL SELECT 'jcrew', 'J.Crew' UNION ALL SELECT 'coach', 'Coach'
    UNION ALL SELECT 'kate spade', 'Kate Spade' UNION ALL SELECT 'dickies', 'Dickies'
    UNION ALL SELECT 'duluth trading', 'Duluth Trading' UNION ALL SELECT 'duluth', 'Duluth Trading'
    UNION ALL SELECT 'orvis', 'Orvis' UNION ALL SELECT 'burberry', 'Burberry' UNION ALL SELECT 'burberrys', 'Burberry'
    UNION ALL SELECT 'gucci', 'Gucci' UNION ALL SELECT 'prada', 'Prada'
    UNION ALL SELECT 'louis vuitton', 'Louis Vuitton' UNION ALL SELECT 'lv', 'Louis Vuitton'
    UNION ALL SELECT 'salomon', 'Salomon' UNION ALL SELECT 'birkenstock', 'Birkenstock'
    UNION ALL SELECT 'timberland', 'Timberland' UNION ALL SELECT 'brooks brothers', 'Brooks Brothers'
) a ON a.brand = b.name;

INSERT OR IGNORE INTO brand_models (brand_id, name, aliases)
SELECT b.id, m.name, m.aliases FROM brands b JOIN (
              SELECT 'Carhartt' AS brand, 'Detroit' AS name, 'detroit' AS aliases
    UNION ALL SELECT 'Carhartt WIP', 'Detroit', 'detroit'
    UNION ALL SELECT 'Carhartt', 'Active Jacket', 'active jacket|active hooded|j130'
    UNION ALL SELECT 'Carhartt', 'Chore Coat', 'chore coat|chore jacket|c001'
    UNION ALL SELECT 'Carhartt', 'Double Knee', 'double knee|double front|b01'
    UNION ALL SELECT 'Patagonia', 'Retro-X', 'retro x|retrox'
    UNION ALL SELECT 'Patagonia', 'Synchilla', 'synchilla|snap t|snap-t'
    UNION ALL SELECT 'Patagonia', 'Better Sweater', 'better sweater'
    UNION ALL SELECT 'Patagonia', 'Baggies', 'baggies'
    UNION ALL SELECT 'The North Face', 'Nuptse', 'nuptse|700 fill'
    UNION ALL SELECT 'The North Face', 'Denali', 'denali'
    UNION ALL SELECT 'Arc''teryx', 'Beta', 'beta ar|beta lt|beta sl|beta jacket'
    UNION ALL SELECT 'Arc''teryx', 'Atom', 'atom lt|atom ar|atom sl|atom hoody'
    UNION ALL SELECT 'Levi''s', '501', '501'
    UNION ALL SELECT 'Levi''s', '505', '505'
    UNION ALL SELECT 'Levi''s', '550', '550'
    UNION ALL SELECT 'Levi''s', 'Trucker', 'trucker|type iii|type 3'
    UNION ALL SELECT 'Nike', 'Air Max', 'air max|airmax'
    UNION ALL SELECT 'Nike', 'Dunk', 'dunk'
    UNION ALL SELECT 'Nike', 'Air Force 1', 'air force 1|af1|air force one'
    UNION ALL SELECT 'Dr. Martens', '1460', '1460'
    UNION ALL SELECT 'Barbour', 'Bedale', 'bedale'
    UNION ALL SELECT 'Barbour', 'Beaufort', 'beaufort'
    UNION ALL SELECT 'Filson', 'Mackinaw', 'mackinaw|cruiser'
    UNION ALL SELECT 'Polo Ralph Lauren', 'Polo Bear', 'polo bear'
) m ON m.brand = b.name;

INSERT OR IGNORE INTO item_weights (item_type, ounces) VALUES
    ('tshirt', 7), ('shirt', 10), ('polo', 9), ('sweatshirt', 20), ('hoodie', 24), ('sweater', 22),
    ('fleece', 26), ('vest', 18), ('jacket', 40), ('coat', 56), ('jeans', 26), ('pants', 22),
    ('shorts', 12), ('dress', 14), ('skirt', 12), ('sneakers', 52), ('boots', 72), ('shoes', 44),
    ('sandals', 30), ('bag', 28), ('hat', 8), ('belt', 10), ('scarf', 8), ('item', 24);

-- Rough USPS Ground Advantage retail-style estimates. UNVERIFIED: replace with
-- the rates you actually pay (platform labels are usually cheaper).
INSERT OR IGNORE INTO shipping_rates (service, max_ounces, rate_cents) VALUES
    ('usps_ground_advantage', 4, 550), ('usps_ground_advantage', 8, 625),
    ('usps_ground_advantage', 12, 700), ('usps_ground_advantage', 15, 800),
    ('usps_ground_advantage', 32, 1000), ('usps_ground_advantage', 48, 1200),
    ('usps_ground_advantage', 80, 1500), ('usps_ground_advantage', 160, 2100),
    ('usps_ground_advantage', 320, 3000);
