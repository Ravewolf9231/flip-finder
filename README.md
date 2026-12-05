# Flip Finder

A Windows app that finds underpriced clothing and gear, estimates resale profit from real sold prices,
and tracks your flips for taxes. It ranks deals; you decide what to buy.

## Install

**Build the .exe on Windows** (needs Python 3.11+ from python.org):

```powershell
powershell -ExecutionPolicy Bypass -File packaging\build_windows.ps1
```

This runs the tests, then produces `dist\FlipFinder\FlipFinder.exe` and `dist\FlipFinder-windows.zip`.
If the project is on GitHub, the **Build Windows app** workflow (Actions tab → Run workflow) builds the
same zip on a Windows machine for you.

**Or run from source:** `pip install -e ".[dev]"`, then `flipfinder gui`.

Your data lives in `%APPDATA%\FlipFinder` (database and purchase photos). Back that folder up.

## First run

1. **Settings → eBay developer keys.** Create a production keyset at developer.ebay.com and paste the
   App ID and Cert ID. They're saved in Windows Credential Manager. Press *Test connection*.
2. **Settings → Platform fees.** The fee rates are starting guesses and are marked unverified. Check each
   platform's fee page, fix the rows, and press *Mark verified today*. Same for shipping label rates.
3. **Settings → Profit assumptions.** Where you resell, whether buyers pay shipping, and your purchase
   sales tax rate (0 if you buy with a resale exemption certificate).
4. **Searches → Add search.** For example "carhartt detroit jacket", max price $60, alert when profit
   is at least $15. Press *Run all now*.
5. **Add sold prices.** The score needs comps. eBay's sold-price API requires approval from eBay (apply
   early). Until then: *Import → Sold prices*, entering sales you research in Terapeak or eBay's
   sold search (the *eBay sold search* button on the Deals tab opens it for the selected item).

The app keeps searching every few hours while it runs in the system tray, and shows a Windows
notification for new deals outside quiet hours.

## Tabs

| Tab | What it does |
|---|---|
| Deals | Every active listing scored 0-100, with profit, ROI, comps, and risk flags. Buttons for Google Lens, eBay sold search, cart, and logging a purchase. |
| Hot & cheap | Models selling fast right now with listings well below their median and still profitable. |
| Cart | Finds the cheapest way to buy what's in the cart: applies your promotions, combined shipping, and the same item listed elsewhere. |
| Promotions | Deals you know about: percent or dollar off, quantity discounts, spend thresholds, bundles, buy-X-get-Y, free shipping thresholds, stackable codes. |
| Tracker | Purchases, photos, where each item is listed, sales, monthly totals, CSV export for taxes, and a check of how accurate the predictions were. |
| Searches | Saved searches, quiet hours, refresh interval. |
| Import | Poshmark, Depop, Mercari, Grailed, Vinted listings (quick add or CSV), sold comps, brand dictionary. |
| Settings | eBay keys, profit assumptions, fee table, shipping rates. |

## How the numbers work

- **Expected sale price** is the lower quartile of matching sold comps from the last 90 days, not the
  median, so estimates are conservative.
- **Comps match** by brand and model when the title names a known model (e.g. Carhartt Detroit, Levi's
  501), otherwise by brand, item type, and shared title words. Size matches are preferred when there
  are at least 3.
- **Confidence** grows with comp count: 2 comps ≈ 29%, 10 ≈ 67%, 25 ≈ 83%.
- **Flip score**: profit (up to 35), ROI (15), speed of sale (20), and confidence (20), plus 5 for local
  pickup, minus risk penalties (replica wording, price far under comps, new or low-rated seller, no tag
  photo, unknown shipping). A losing flip scores 5 at most.
- **Probable sales**: a listing that drops out of two complete runs of the same search in a row is
  marked gone and counted as a half-weight comp. If it reappears, that's undone.
- **Duplicates**: listing photos are hashed, and the same item on several platforms shows once, as the cheapest copy.

## Command line

`flipfinder-cli.exe` ships next to the app (or `flipfinder` from source):

```
flipfinder run                                    # one search cycle; prints alerts
flipfinder profit --platform ebay --buy 25 --comps 70,80,85,95,110 --ship-charged 9 --label 8.50 --max-buy --min-profit 20
flipfinder import-listings poshmark listings.csv
flipfinder import-comps ebay sold.csv --source terapeak
flipfinder export flips-2026.csv --year 2026
```

To search while the app is closed, add a Windows Task Scheduler task that runs
`flipfinder-cli.exe run` every few hours.

## Limits to know about

- **Poshmark, Depop, Mercari, Grailed, and Vinted** have no public API, so the app doesn't visit
  them. You bring listings in by quick add or CSV. Scraping them would break their terms.
- **The eBay adapter is tested against eBay's documented response format, not live eBay**, because the
  keys weren't available while building it. Use *Test connection* on first run.
- **Brand sale pages:** add their promotions in the Promotions tab and the items through quick add.
- **Taxes:** the CSV export is a record, not tax advice. Resale income is taxable, and Pennsylvania has
  its own sales tax rules for resellers. Ask a tax professional.

## Development

```
pip install -e ".[dev,build]"
pytest                        # GUI test runs offscreen
pyinstaller packaging/flipfinder.spec
```

| Module | Role |
|---|---|
| `db/schema.sql`, `db/seed.sql` | Tables, views, starter fees, brands, shipping rates |
| `sources/ebay.py` | eBay Browse API (listings) and Marketplace Insights (sold, needs approval) |
| `matching.py` | Title → brand, model, item type, size, condition |
| `comps.py`, `profit.py`, `fees.py`, `shipping.py` | Comps, profit, fees, label estimates |
| `scoring.py`, `evaluate.py` | Risk flags, flip score, scoring every listing |
| `ingest.py`, `hot.py`, `dedupe.py` | Snapshots, sold detection, hot & cheap, photo duplicates |
| `deals.py` | Promotion rules and cart optimizer |
| `tracker.py`, `imports.py` | Purchases, sales, tax export, CSV imports |
| `alerts.py` | Saved searches, refresh cycle, quiet hours |
| `gui/` | PySide6 app |
