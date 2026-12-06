# Property Manager — property management dashboard

Full-stack property management tool: scans repair receipts with an AI vision model,
tracks rent, tenants, mortgages, vacancies, vendors, property items with service
history and recurring maintenance reminders, and exports everything to Excel.
Year-end tax totals (per property, per category) are one click away.

## Screenshots

![Dashboard](docs/screenshots/dashboard.png)
**Dashboard** — properties list with per-property rent status (**Paid · Late · Due · Overdue**), status badges, task reminder badges (red = overdue, orange = due soon), and receipt counts. Below: year-end expense totals by property and category. The **↓ Export** panel filters by property, year, and dataset (receipts, rent, items & service) and downloads as Excel.

![Property detail](docs/screenshots/property-detail.png)
**Property detail** — tabbed deep-dive: **Info** (mortgage, lease details, tenants, rent tracker, rent rate history, vacancies, tagged vendors), **Items** (appliances/fixtures with service log, vendor tags, and recurring task reminders), **Receipts** (every expense for that property, editable inline).

![Review queue](docs/screenshots/review.png)
**Receipts** — *Review Queue*: AI-flagged receipts with the scan image and three differing reads side-by-side. *Categories*: editable work-type list with aliases and catch-all fallback.

![Properties](docs/screenshots/properties.png)
**Properties** — the full registry linking receipt numbers to addresses, owners, and statuses.

![Categories](docs/screenshots/categories.png)
**Audit Log** — complete timestamped trail of every action with filters by type, property, and date range.

> **Note:** screenshots may not reflect the latest UI — retake from a running instance after deploy.

---

## The flow (property manager's side)

1. After completing a repair, the property manager writes the **property number** (e.g. `3445`) and a
   **category** (the default set is electrical / plumbing / appliance / labor /
   wood / paint / general, but the list is editable — see below) on the receipt.
   To capture a specific line item instead of the whole receipt total, they **circle**
   that item's price.
2. The receipt is scanned with the iScan wand.
3. The scan lands in the watch folder → the app reads it automatically →
   a Mac notification appears ("Receipt saved" or "Receipt needs review").

That's it. No typing. The property manager only opens the app to review totals, fix the occasional
flagged receipt, or export to Excel.

## How accuracy is handled

Every receipt is read **3 times** by the vision model. If all three reads agree
on the property number, category, and amount, it's saved as confident. If they
disagree, it's still saved (best guess) but flagged **"needs review"** — it shows
up in the Review tab with the receipt image and the three differing reads so the
manager can fix and confirm it. Costs are never silently guessed.

- If a line item is **circled**, that item's price is used (`amount_basis: circled_item`).
- Otherwise the **receipt total** is used (`amount_basis: receipt_total`).

## Setup

### On a new Mac (from the download) — full walkthrough

Setting this up on a fresh, non-developer Mac takes ~15 minutes. You need this
folder, an internet connection, and your OpenAI API key.

**0. Put the folder on the Desktop and open Terminal.** Move the
`property-manager` folder to the Desktop. Open Terminal (`Cmd + Space`, type
`Terminal`, press Return), then:

```bash
cd ~/Desktop/property-manager
```

**1. Make sure Python 3 is installed** — this is the one dependency that is *not*
included in the download.

```bash
python3 --version
```

- Prints `Python 3.9` or higher → skip to step 2. ✅
- Says "command not found" or a popup appears → install Python:
  1. Open <https://www.python.org/downloads/macos/> in Safari and download the
     latest **"macOS 64-bit universal2 installer"** (a `.pkg` file).
  2. Double-click it and click through **Continue → Agree → Install** (it may ask
     for the Mac's password).
  3. **Install the security certificates:** Finder → **Applications → Python 3.x**
     → double-click **`Install Certificates.command`**. Skipping this makes the
     app fail to reach OpenAI with an `SSL: CERTIFICATE_VERIFY_FAILED` error.
  4. **Quit and reopen Terminal**, run `cd ~/Desktop/property-manager` again, and
     confirm `python3 --version` now works.

  Internet is also required for the next step (it downloads ~9 packages).

**2. Add your OpenAI API key** — do this *before* installing, so the service
starts already knowing the key (no restart needed):

```bash
cp .env.sample .env
open -e .env      # replace sk-... on the OPENAI_API_KEY line, then Save (Cmd+S) & close
```

**3. Run the installer.** It builds a fresh Python environment, downloads the
app's dependencies, keeps the `.env` you just made, and installs the always-on
service. Takes a few minutes and prints a lot — that's normal; wait for
**"✅ Done."**

```bash
bash scripts/install.sh
```

**4. Open the dashboard and create a shortcut icon:**

```bash
open "http://127.0.0.1:5000"
```

Then, in Finder, drag **`Property Manager.command`** (inside the folder) onto the
Desktop for a one-click icon. See **Troubleshooting** below if anything sticks.

**5. Test it end to end.** On a receipt, write a property number (e.g. `3445`)
and a category (electrical / plumbing / appliance / labor / wood / paint), then
scan it and plug the scanner in. New scans auto-import and process, a Mac
notification pops ("Receipt saved" / "Receipt needs review"), and the receipt
appears on the dashboard — anything the AI was unsure about lands in the
**Review** tab.

### Already have Python (e.g. your own dev machine)

```bash
cd property-manager
bash scripts/install.sh
```

This creates a Python venv, installs dependencies, writes a `.env` (copying the
OpenAI key from `../tv-script/.env` if present), and installs an always-on macOS
background service that:

- watches the scan folder and processes new receipts, and
- serves the web UI at <http://127.0.0.1:5000>,

both starting automatically at login.

**Open the dashboard:** double-click **`Property Manager.command`** (it opens the
browser, starting the service first if needed).

> **Note:** the always-on service starts when you run `install.sh` from a normal
> login session, and again at every login. If you edit `.env` later, restart it
> with `launchctl kickstart -k gui/$(id -u)/com.propertymanager.app`.

### Getting scans in (the scanner)

Wand scanners save to their own microSD card; they don't stream into a folder.
So the scans have to land in the watch folder (`~/PropertyReceipts/inbox`), which
triggers processing. Two ways:

**Auto-import (recommended).** When the scanner (in USB/disk mode) or its SD card
is plugged in, the app automatically copies new scans into the inbox — just
plug in and walk away. Originals stay on the card; re-plugging never
re-imports (files are tracked by content hash).

- By default it imports from any mounted volume that has a `DCIM` folder (the
  camera/scanner convention), so unrelated drives are ignored.
- Once you know the scanner's volume name, set `SCANNER_VOLUME=<name>` in `.env`
  to lock importing to only that drive (most precise/safe).
- Manual trigger / testing: `python tools/import_card.py [/Volumes/NAME]`.

**Manual.** Just drag the scan files into `~/PropertyReceipts/inbox` yourself.

If the scanner can save directly to a folder, point it at `WATCH_DIR` instead.

## Running without the background service

```bash
./venv/bin/python run_all.py        # watcher + web UI together
./venv/bin/python run_web.py        # web UI only
./venv/bin/python run_watcher.py    # watcher only
python tools/process.py receipt.jpg # process one file by hand (testing)
```

## The admin view (web UI)

The web UI is the admin's control panel. Navigation: **Dashboard · Receipts · Documents · Audit · Vendors · Forms**.

### Dashboard
Year-at-a-glance expense table: one row per property, one column per expense category,
with totals. Use the year dropdown to switch years. A yellow banner appears when
receipts need review.

The properties list is also on the Dashboard — Add, Edit, and Delete properties without
leaving the main view.

**↓ Export** button opens an export panel with:
- **Property** — all properties, or scope to one.
- **Year** — all years, or a specific one.
- **Include** — checkboxes for Receipts, Rent payments, Items & service. Any combination.
- Downloads an Excel workbook with one sheet per selected dataset.

### Properties
The registry that links the short numbers written on receipts to full addresses.
Clicking a property opens its detail page, where you can set:
- **Address**, **Owner**, **Status**, **Notes** — displayed in the UI and exports.
- **Status** options: Vacant · Rented · Owner Occupied · Late on Rent · 14 Day Notice · Eviction in Progress.
- **Lease info** — lease type (Annual / Month-to-Month / Other), lease start and end dates, security deposit.
- **Mortgage** — lender (with clickable website link), loan type (Conventional / FHA / VA / USDA / Jumbo), interest rate, loan term, monthly P&I, original amount, origination date, notes. Displayed as a stat grid; add or edit from the same page.
- **Tenants** — name, phone, email for each current tenant.
- **Rent tracker** — log each monthly payment's amount, date received, format (bank / check / cash), and late flag.
- **Rent rate history** — track contractual monthly rates and when they changed.
- **Expense receipts** — every receipt for that property, editable inline.
- **Vendors** (Info tab) — tag one or more vendors to the property; create new vendors inline.

The **Items** tab tracks appliances, fixtures, and systems for each property. Each item supports:
- **Cost tracking** — purchase/install cost (with date) on the item itself, plus a cost field on every service record. The tab shows a **lifetime cost** per item (purchase + all service) and a **total invested** summary for the property. All cost events are date-stamped so they can be queried and cross-tabulated by item, type, property, or date range.
- **Service log** — date, description, and cost of every service visit.
- **Vendor tags** — multiple vendors per item (e.g. the HVAC company that serviced it historically).
- **Task reminders** — recurring maintenance tasks (Weekly / Bi-weekly / Monthly / Yearly) anchored to a "start from" date. Overdue or soon-due tasks surface as a badge on the property card on the Dashboard.

### Receipts
Two sub-tabs on one page:

**Review Queue** — receipts the AI wasn't confident about. Each card shows the reason for review,
the three AI reads side-by-side, and the scan image. Fix any wrong fields and click **Confirm** to file.
A badge on the nav link shows the pending count.

**Categories** — the work types the AI is allowed to assign. Edit to match what the property manager
actually writes on receipts. Each category supports **aliases** (alternate spellings) and one can be
set as the **catch-all** fallback for anything unrecognized.

### Vendors
A global list of contractors and service companies used across your portfolio. Each vendor stores:
**Name**, **Phone**, **Website**, and **Notes** (specialties, contact person, pricing terms, etc.).

Vendors can be tagged to:
- **Properties** (Info tab → Vendors section) — e.g. a property management company or regular contractor for that building.
- **Items** (Items tab → each item card) — e.g. the HVAC company that services a specific furnace. An item can have multiple vendors; a vendor can serve multiple properties and items.

From any tagging dropdown you can also **Create & tag** a brand-new vendor inline, without leaving the property page.

The dedicated **Vendors** nav tab lists all vendors with their associated properties and items (as clickable links), and lets you add, edit, or delete vendors globally.

### Audit Log
Complete timestamped trail of every action taken in the app: receipt updates, confirmations, deletions,
property adds/edits/deletes, category changes, rent saves, tenant changes, vendor adds/edits/deletes,
vendor tag/untag events, and task reminder adds/completions/deletes.

Filters: **Type** (receipt / property / category / rent / tenant / mortgage / vendor / task reminder) · **Property #** · **Date range**.
Actions are color-coded: green = add/confirm, blue = edit, red = delete.

## Receipt images & audit

Every scan is kept for audit:

- The **original file** is archived unchanged to `images/processed/` (filenames are
  timestamp + content-hash, so nothing is ever overwritten), plus a downscaled
  JPEG preview for fast display.
- Each record stores a **SHA-256 hash** of the original — proof the stored image
  matches what was read.
- In the UI, every receipt shows its image with a **🔍 View full receipt** link
  (property pages and the Review tab).
- The **Excel export** has a clickable **"Open scan"** link per receipt that opens
  the stored original straight from the spreadsheet.

## Categories

The **Categories** tab manages the work types written on receipts. Don't
assume the defaults match how the property manager labels things — edit the list to match
the words actually used on receipts. Each category can have:

- **aliases** — other words the AI might read that should map back to it (e.g.
  `lumber`, `carpentry` → `wood`).
- a **catch-all** — one category flagged as the fallback (default `general`).
  Anything the AI can't match lands there. Set it to "none" instead and unmatched
  receipts get flagged for review.

The list is stored in `data/categories.json` and drives three things: the words
the AI is allowed to pick, the per-category columns on the dashboard, and the
columns in the Excel export. Like properties, you can hand-edit the file (a bare
`["electrical", "plumbing", ...]` list is also accepted).

## Public data integrations

The app pulls several public datasets automatically — no manual data entry required.

### County assessor (Pierce & King County)
On each property's detail page, the **Refresh assessor data →** button queries the county's public GIS API and saves:

| Field | Source |
|-------|--------|
| Parcel number | Pierce County FeatureServer / King County MapServer |
| Taxable value, land value, improvement value | Pierce County only |
| Lot size (acres) | Pierce County only |
| Precise lat/lng (parcel centroid) | Pierce County only |

King County returns the parcel PIN plus a link to the eReal Property page for assessed values.
Data is fetched on demand; county assessors typically refresh values each November/December.

### HUD Fair Market Rents
The **Get fair market rents →** button fetches HUD's FMR for the property's ZIP code — Studio through 4 BR monthly rents — from the HUD User API.

Requires a free API token: register at <https://www.huduser.gov/hudapi/public/register/developer>
and set `HUD_API_TOKEN` in your environment (`.env` or Railway variables).

### Map overlays
The dashboard map includes toggleable overlays:

| Overlay | Source |
|---------|--------|
| County boundaries | Census Bureau TIGERweb |
| City/place boundaries | Census Bureau TIGERweb |
| FEMA Flood Zones | FEMA National Flood Hazard Layer (NFHL) tile service |

Flood zones render at zoom levels 10 + and use FEMA's standard color scheme (blue = Special Flood Hazard Area).

## Where everything lives

All application data is stored in **PostgreSQL** (hosted on Railway in production, or any `DATABASE_URL` locally).
Tables: `properties`, `shells`, `categories`, `receipts`, `rent_payments`, `rent_history`, `tenants`,
`mortgages`, `property_items`, `item_service`, `item_tasks`, `vacancy_periods`,
`vendors`, `property_vendors`, `item_vendors`, `public_forms`, `audit_log`.

```
images/processed/   archived scan originals + JPEG previews
images/failed/      scans that errored — reprocess with python tools/process.py <file>
logs/app.log        service logs
.env                config (DATABASE_URL, OPENAI_API_KEY, etc.)
```

## Tests

The money math (amount parsing + per-property/per-category/year totals, and the
Excel summary), vacancy duration logic, vendor CRUD/association logic, task
reminder status bucketing and next-due interval math, and item cost aggregation
are covered by tests. The vendor tests use mocked DB connections and include an
audit coverage check that verifies every mutation route calls `_audit`. They run
without any real database or external services:

```bash
./venv/bin/python -m unittest discover -s tests
```

## Configuration (`.env`)

| Key | Default | Notes |
|-----|---------|-------|
| `DATABASE_URL` | — | required — PostgreSQL connection string |
| `OPENAI_API_KEY` | — | required |
| `OPENAI_MODEL` | `gpt-4o` | vision-capable model |
| `WATCH_DIR` | `~/PropertyReceipts/inbox` | folder watched for scans |
| `CONSENSUS_RUNS` | `3` | times each receipt is read |
| `WEB_PORT` | `5000` | local UI port |
| `NOTIFY` | `true` | Mac notifications on/off |
| `APP_USER_1_NAME` | — | username for slot 1 (supports slots 1–3) |
| `APP_USER_1_PASS` | — | password for slot 1 |
| `HUD_API_TOKEN` | — | optional — enables HUD Fair Market Rent lookups (free token at huduser.gov) |

## Troubleshooting

- **`python3: command not found`** — Python isn't installed; see step 1 of the
  new-Mac setup above.
- **`SSL: CERTIFICATE_VERIFY_FAILED`** — you installed Python from python.org but
  skipped the certificate step: Finder → Applications → Python 3.x → double-click
  **`Install Certificates.command`**, then restart the service.
- **Restart the service** (after editing `.env`, or if it seems stuck) —
  `launchctl kickstart -k gui/$(id -u)/com.propertymanager.app`.
- **Is the service running?** — `launchctl list | grep propertymanager`
  (a number in the first column means it's running).
- **Nothing happens after scanning** — confirm the scanner saves into `WATCH_DIR`
  (`tail -f logs/app.log` to watch processing live). Note auto-import only fires
  when a card is *newly* plugged in; if it's already connected, run
  `./venv/bin/python tools/import_card.py` to pull scans now.
- **A receipt errored** — it's moved to `images/failed/`; fix/rescan, or
  reprocess with `python tools/process.py images/failed/<file>`.
- **Stop / remove the service** — `bash scripts/uninstall.sh` (data is kept).
- **Costs** — each receipt = 3 vision calls; at ~30 properties this is pennies,
  but you can set `CONSENSUS_RUNS=1` to read once.

## Remove the service

```bash
bash scripts/uninstall.sh
```
