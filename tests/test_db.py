import sqlite3

import pytest

from flipfinder.db import SCHEMA_VERSION, connect, current_version, init_db
from flipfinder.fees import FeeScheduleError, load_fee_schedule


def test_init_is_idempotent(conn):
    init_db(conn)
    init_db(conn)
    assert current_version(conn) == SCHEMA_VERSION
    assert conn.execute("SELECT COUNT(*) FROM fee_schedules f JOIN platforms p ON p.id = f.platform_id "
                        "WHERE p.code = 'ebay'").fetchone()[0] == 4


def test_seed_does_not_overwrite_user_fee_edits(conn):
    conn.execute("UPDATE fee_schedules SET percent_bps = 1500, verified_on = '2026-12-01' "
                 "WHERE fee_kind = 'payment_processing'")
    init_db(conn)
    row = conn.execute("SELECT percent_bps FROM fee_schedules WHERE fee_kind = 'payment_processing'").fetchone()
    assert row[0] == 1500


def test_foreign_keys_enforced(conn):
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO listings (platform_id, external_id, title, price_cents, first_seen_at, last_seen_at) "
                     "VALUES (999, 'x', 't', 100, '2026-01-01', '2026-01-01')")


def test_money_columns_reject_negative(conn):
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO purchases (title, purchased_at, price_cents) VALUES ('x', '2026-01-01', -5)")


def test_deal_rule_params_must_be_json(conn):
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO deal_rules (name, scope, rule_type, params_json) "
                     "VALUES ('bad', 'platform', 'percent_off', 'not json')")


def test_pnl_view(conn):
    conn.execute("INSERT INTO purchases (id, title, purchased_at, price_cents, inbound_shipping_cents, tax_paid_cents) "
                 "VALUES (1, 'Carhartt WIP Detroit Jacket L', '2026-11-01', 2500, 800, 150)")
    conn.execute("INSERT INTO purchases (id, title, purchased_at, price_cents) VALUES (2, 'Unsold tee', '2026-11-02', 500)")
    conn.execute("INSERT INTO sales (purchase_id, sold_at, sale_price_cents, shipping_charged_cents, "
                 "platform_fees_cents, shipping_label_cents, supplies_cents, marketplace_tax_cents) "
                 "VALUES (1, '2026-11-15', 8500, 900, 1318, 850, 50, 600)")
    sold = conn.execute("SELECT * FROM v_flip_pnl WHERE purchase_id = 1").fetchone()
    # 9400 revenue - 2218 selling costs - 3450 basis; marketplace tax is excluded
    assert sold["net_profit_cents"] == 3732
    assert sold["days_held"] == 14
    assert conn.execute("SELECT net_profit_cents FROM v_flip_pnl WHERE purchase_id = 2").fetchone()[0] is None
    month = conn.execute("SELECT * FROM v_monthly_totals").fetchone()
    assert (month["month"], month["items_sold"], month["net_profit_cents"]) == ("2026-11", 1, 3732)


def test_load_fee_schedule_respects_effective_dates(conn):
    pid = conn.execute("SELECT id FROM platforms WHERE code = 'depop'").fetchone()[0]
    conn.execute("UPDATE fee_schedules SET effective_to = '2027-01-01' WHERE platform_id = ?", (pid,))
    conn.execute("INSERT INTO fee_schedules (platform_id, fee_kind, effective_from, percent_bps, fixed_cents) "
                 "VALUES (?, 'payment_processing', '2027-01-01', 400, 50)", (pid,))
    old = load_fee_schedule(conn, "depop", "2026-12-31")
    new = load_fee_schedule(conn, "depop", "2027-01-01")
    assert old.tiers[0].percent_bps == 330
    assert new.tiers[0].percent_bps == 400


def test_platform_without_fees_is_refused(conn):
    with pytest.raises(FeeScheduleError, match="No fee rates"):
        load_fee_schedule(conn, "mercari")
    with pytest.raises(FeeScheduleError, match="Unknown platform"):
        load_fee_schedule(conn, "nope")
