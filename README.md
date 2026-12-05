# Flip Finder

A Windows app that finds underpriced clothing and gear, estimates resale profit from real sold prices,
helps you list and sell what you buy, and tracks your flips for taxes. It ranks deals and coaches
listings; you decide what to buy and what to post.

## Install

1. Open the **[Releases page](https://github.com/Ravewolf9231/flip-finder/releases/latest)** and download
   `FlipFinder-Setup-<version>.exe`.
2. Run it. It installs for your Windows user only (no admin password), adds Flip Finder to the Start
   menu and desktop, and opens it. Windows SmartScreen may warn about an unrecognized app because the
   installer isn't code-signed: choose *More info → Run anyway*.
3. The **setup assistant** opens the first time and sets everything up in a couple of minutes: where you
   sell, your ZIP and shipping, starter deal searches (Carhartt, Levi's, Patagonia, North Face, and more,
   or your own), your eBay, Depop, and AI accounts, start-with-Windows, and searching while the app is
   closed. Skip anything; *Help → Setup assistant* reopens it.

Had an older unzipped copy? Install this way once; the app offers to delete the old folder for you.

Your data lives in `%APPDATA%\FlipFinder` (database and purchase photos), separate from the program, so
installing, updating, and uninstalling never touch it. Back that folder up.

**Build it yourself instead:** `powershell -ExecutionPolicy Bypass -File packaging\build_windows.ps1` (needs
Python 3.11+), or run from source with `pip install -e ".[dev]"` then `flipfinder gui`.

## Updates

Every change that passes the tests is published as a new release automatically. The app checks for one
when it starts (at most every 12 hours; turn it off in *Settings → Updates and setup*) and asks:

- **Update now**: downloads the installer, checks its SHA-256 checksum, closes, updates, and reopens in
  about a minute. The update replaces the old program files instead of adding to them, and the
  downloaded installer is deleted next time the app starts, so nothing piles up.
- **Later**: nothing changes. An **Update to x.y.z** button stays in the top-right corner to install it
  whenever you like.
- **Skip this version**: no reminders for that version. *Help → Check for updates* still offers it, and
  the next version is offered as usual.

## No deals?

The Deals tab says why, with a button for each fix (also *Help → Why are there no deals?* and
`flipfinder doctor`). Deals need three things:

1. **Somewhere to search.** eBay developer keys (free: developer.ebay.com → create a *Production*
   keyset → App ID and Cert ID; if eBay shows the keyset as disabled, finish the step it asks for on that
   page), or Depop through Oxylabs or Parallel.
2. **Saved searches.** Pick starter ones in the setup assistant or add your own in the Searches tab.
3. **Sold prices.** A deal is a listing priced well under what the same item sells for, so the app needs
   recent sales to estimate profit. eBay's sold-price API needs eBay's approval, so either add some in
   *Import → Sold prices*, or turn on **Collect eBay sold prices** (Settings → Depop, needs Oxylabs): each
   search run reads the recent sales for each saved search from eBay's sold-items page, at most once a
   week per search. It skips sales whose real price isn't shown (best offer accepted, price ranges).

Problems from the last search stay on the Deals tab until the next run, instead of flashing past in the
status bar. When the app can't read a Depop or eBay page, it saves a copy in
`%APPDATA%\FlipFinder\diagnostics` so the reader can be fixed.

## First run (by hand)

The setup assistant covers most of this. The rest, or if you skipped it:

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

Optional, for selling and Depop:

6. **Settings → Sell on eBay.** To publish listings from the app: in your eBay developer account, create a
   RuName (User Tokens page), paste it, enter your ship-from ZIP, press *Connect…*, sign in to eBay, and
   paste back the address eBay shows. Then *Load policies* and pick your shipping, payment, and return
   policies (create them at ebay.com/bp/manage if you have none).
7. **Settings → Depop.** Depop blocks apps from loading its pages (it answers "403 Forbidden"), so the app
   uses one of two paid services. **Oxylabs** (Web Scraper API) loads Depop's real search page for you:
   enter the API username and password from the Oxylabs dashboard. **Parallel** (platform.parallel.ai)
   searches the web for Depop listings: paste its API key. With both, *Automatic* uses Oxylabs. Press
   *Test Depop search* to check it works. Saved searches then include Depop, and *Tools → Find on Depop*
   searches on demand. Each search is billed by the service.
8. **Settings → AI listing review.** For Claude's opinion on a listing: run `ant auth login` once (Anthropic's
   command-line tool), or set `ANTHROPIC_API_KEY`, or paste a key. Each opinion is a paid API call.

Run `flipfinder-cli.exe doctor` to see what's set up.

## Tabs

| Tab | What it does |
|---|---|
| Today | Your daily list: what to photograph, list, reprice, or follow up on, in order. Profit this month, cash tied up in inventory, a weekly listing goal, and a tip. Double-click a to-do to go there. |
| Sell | Pick an item and the app drafts the listing (title, price from comps, description template, photos). A live coach scores it 0-100 and says what to fix. *Where to sell* compares your payout on each platform. Publish to eBay directly, or copy the text and open Poshmark, Depop, Mercari, Grailed, or Vinted to paste it. Live listings show days listed, views, likes, and a health check (fresh, ok, slow, stale) with what to do next. |
| Deals | Every active listing scored 0-100, with profit, ROI, comps, and risk flags. Buttons for Google Lens, eBay sold search, cart, and logging a purchase. |
| Hot & cheap | Models selling fast right now with listings well below their median and still profitable. |
| Cart | Finds the cheapest way to buy what's in the cart: applies your promotions, combined shipping, and the same item listed elsewhere. |
| Promotions | Deals you know about: percent or dollar off, quantity discounts, spend thresholds, bundles, buy-X-get-Y, free shipping thresholds, stackable codes. |
| Tracker | Purchases, photos, where each item is listed, sales, monthly totals, CSV export for taxes, and a check of how accurate the predictions were. |
| Searches | Saved searches, quiet hours, refresh interval. |
| Import | Poshmark, Depop, Mercari, Grailed, Vinted listings (quick add or CSV), sold comps, brand dictionary. |
| Settings | eBay keys, profit assumptions, fee table, shipping rates. |

## How to sell, step by step

Press **Sell step by step** (Sell tab, Today tab, or the *Sell* menu), or double-click an item under
*Ready to list*. One screen per step, each checked off as you go:

1. **Take the photos**: a shot list (front, back, brand tag, size tag, close-ups, flaws, measurements). Add
   them, mark which is the tag or a flaw, drag to reorder. The first photo is the cover.
2. **Fill in the details**: brand, size, color, item type, department, condition.
3. **Measure it**: the right measurements for the item type (pit to pit and length for tops; waist and
   inseam for jeans), with how to take each one.
4. **Set the price**: pick *sell fast*, *typical*, or *top end* from your sold comps, or type your own. It
   shows what you'd get paid after fees and the label, and your profit.
5. **Title and description**: written for you from the details, with words buyers search for. Edit freely.
6. **Choose where to sell**: your payout on each platform side by side. Switching keeps your work.
7. **Post it**: numbered steps for that platform's sell form. On eBay, *Publish to eBay* posts it for
   you. Elsewhere, *Copy listing & open site* copies the text and opens the sell page. Paste the link and
   press *I posted it*.

Then it shows what to do after posting and when it sells (packing and shipping), and offers the next
item. *Save and finish later* keeps everything. The Sell tab's *Steps* panel shows the same checklist for
whatever draft is open. *Sell → How to sell (guide)* has the whole guide with posting steps for every
platform. When you record a sale, the app shows the shipping steps.

## Selling and the listing coach

Every tip says where it comes from, so you can judge it:

- **your sold comps (n)**: the sales of matching items you've imported or the app recorded. Price ranges
  (quick sale = 25th percentile, typical = median, top end = 75th), words common in sold titles that your
  title lacks, which weekday they sold, how often they sold with free shipping, and whether cheaper ones
  sold faster.
- **your sales**: your own history in the app: days to sell on each platform, how far below the first list
  price your sales closed, and how many views your sold items had.
- **your listing stats**: views, likes, offers, and (on eBay) search impressions you enter or sync. The
  coach uses them to tell "buyers can't find it" (low impressions: title, keywords, item specifics) from
  "they find it but don't click" (low click-through: cover photo, price) from "they look but don't buy"
  (views without likes or offers: price, flaws, measurements).
- **photo check**: measured from your photo files: size, brightness, sharpness, and cover-photo shape.
- **platform rule** and **platform feature**: published limits (eBay titles are 80 characters) and tools
  like Poshmark's Offer to Likers.
- **common practice**: widely used reseller advice the app hasn't measured for you. It's labeled so.

The app doesn't have outside market data beyond what you give it. More comps means better advice.

**AI opinion (optional).** Sends the draft, its comps summary, and up to 5 photos to Claude, which returns
an attention score, alternative titles, a rewritten description, photo notes, and questions buyers would
still have. Server-side fallbacks are on: if the model declines, Anthropic's API retries on its
recommended fallback model in the same call. Treat it as a second opinion, not data.

## Customize

*View → Customize look & layout* (Ctrl+,) or *Settings → Look and layout*: light, dark, or match Windows;
accent color; text size; compact to spacious rows; which tabs show and in what order; which tab opens
first. **Simple mode** (View menu) shows only Today, Deals, Sell, Tracker, and Settings.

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
flipfinder today                                  # today's to-do list
flipfinder doctor                                 # what's set up and what's missing
flipfinder --version
flipfinder depop "carhartt detroit jacket" --max 60 --add   # search Depop; --add puts results in Deals
flipfinder profit --platform ebay --buy 25 --comps 70,80,85,95,110 --ship-charged 9 --label 8.50 --max-buy --min-profit 20
flipfinder import-listings poshmark listings.csv
flipfinder import-comps ebay sold.csv --source terapeak
flipfinder export flips-2026.csv --year 2026
```

To search while the app is closed, tick *Also search when Flip Finder is fully closed* in the setup assistant (it adds a
Task Scheduler task named "FlipFinder Search" that runs `flipfinder-cli.exe run`; uninstalling removes it).

## Limits to know about

- **Poshmark, Depop, Mercari, Grailed, and Vinted** have no public API, so the app doesn't visit
  them itself. You bring listings in by quick add or CSV, except Depop below.
- **Depop through Oxylabs or Parallel:** a paid service loads or finds Depop listings for you. Oxylabs
  returns the first page of Depop's own search results (what you'd see in a browser); Parallel returns a
  smaller web-search sample. Either way it's not every listing, so a Depop item missing from a search is
  never counted as sold. Depop's page layout isn't a published format: the app reads the data embedded in
  the page, then falls back to product links and the prices next to them. If Depop redesigns its page,
  searches report that nothing could be read until the parser is updated. Prices marked * were read
  from page text; open the link to confirm. Check that your use fits Depop's terms and the service's.
- **Listing for you** works on eBay only (its Sell APIs). Other platforms get copy-and-open: the app copies
  the listing and opens the sell page; you paste, post, and press *Mark listed*.
- **The eBay selling code (publish, price changes, ending, traffic stats) and the Oxylabs and Parallel adapters** are
  tested against their documented formats with fake servers, not live accounts. Try one listing first.
- **Platform limits** (title length, photo counts) change; the coach's numbers are as of this version.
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
| `selling.py`, `coach.py` | Listing drafts, live listings, stats; the listing coach and listing health |
| `sources/ebay_sell.py` | eBay seller sign-in, Inventory API publishing, prices, ending, traffic report |
| `updater.py` | Checks GitHub releases, downloads and verifies the installer, runs it |
| `quickstart.py`, `winsetup.py` | Setup assistant logic; start with Windows and closed-app searches |
| `sources/ebay_sold_page.py` | Recent eBay sales from the sold-items page (via Oxylabs) |
| `diagnose.py` | Why there are no deals, and which button fixes it |
| `sources/oxylabs.py` | Depop's search page through Oxylabs' Web Scraper API, and the page parser |
| `sources/parallel.py` | Depop listings through Parallel Shopping Search, Web Search, and Extract |
| `ai.py` | Optional Claude listing opinion (structured output, photos) |
| `daily.py` | Today: to-dos, snapshot, tip of the day |
| `db/migrations/` | Schema upgrades applied to existing databases on start |
| `alerts.py` | Saved searches, refresh cycle, quiet hours |
| `gui/` | PySide6 app (`sell_tab.py`: Sell, Today, Customize, Depop search; `theme.py`: look and layout) |
