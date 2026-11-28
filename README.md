# Property Manager — receipt scanner & expense tracker

Reads scanned repair receipts with an AI vision model and files them by property
and year, so year-end tax totals (per property, per category) are one click away.

## Screenshots

**Dashboard** — per-property expense totals by category, year selector, and one-click export.
![Dashboard](docs/screenshots/dashboard.png)

**Properties** — registry of managed properties with status badges (Vacant, Late on Rent, 14 Day Notice, Eviction in Progress) and Full Export.
![Properties](docs/screenshots/properties.png)

**Property detail** — rent tracker (amount, date received, format, late flag) alongside the receipt history.
![Property detail](docs/screenshots/property-detail.png)

**Review queue** — receipts the AI flagged; fix and confirm before filing.
![Review queue](docs/screenshots/review.png)

**Categories** — editable work-type list with aliases and a catch-all fallback.
![Categories](docs/screenshots/categories.png)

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

The web UI is the admin's control panel — open it in any browser at
`http://127.0.0.1:5000` or by double-clicking `Property Manager.command`.

### Dashboard
Year-at-a-glance table: one row per property, one column per expense category,
with totals. Use the year dropdown to switch years. A yellow banner appears when
receipts need review. Export buttons:
- **YYYY Export** — single-year Excel workbook (expenses + rent for that year).
- **Full Export** — complete data dump across all years: all properties with
  status, all rent payments, all expense receipts in one workbook.

### Properties
The registry that links the short numbers written on receipts to full addresses.
For each property the admin can set:
- **Address** and **Owner** — displayed in the UI and included in exports.
- **Status** — current tenancy situation, shown as a color-coded badge everywhere:
  - ⬜ *Vacant* — unit is unoccupied.
  - 🟡 *Late on Rent* — payment overdue.
  - 🟠 *14 Day Notice* — formal notice issued.
  - 🔴 *Eviction in Progress* — legal proceedings underway.
- **Notes** — any free-text notes (lease terms, contacts, etc.).

### Property detail page
Drilling into a property shows:
- **Rent tracker** — a row for every month of the selected year. Log each payment's
  amount, date received, format (bank transfer / check / cash), and whether it was
  late. Rows turn green when paid, amber when late. Saved payments can be edited or
  deleted at any time.
- **Expense receipts** — every scanned receipt for that property (with thumbnail
  images), all editable inline: date, vendor, category, amount, notes. The year
  total and per-category breakdown are shown at the top.

### Review queue
Receipts the AI wasn't confident about are held here. Each card shows:
- The reason for review (e.g. "property number unclear", "amount disagreement").
- The three individual AI reads side-by-side so discrepancies are obvious.
- The receipt scan image for visual verification.

Fix any wrong fields, then click **Confirm** to file it. Until confirmed, the
receipt still counts in totals but is marked as unreviewed.

### Categories
The list of expense types the AI is allowed to assign. Edit this to match the
words the property manager actually writes on receipts — wrong defaults will cause
receipts to land in Review. Each category supports **aliases** (alternate spellings
the AI might return) and one category can be set as the **catch-all** fallback for
anything unrecognized.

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

## Properties

The **Properties** tab in the web UI is the place to manage the list — add each
managed property (just the number is required; fill in the address
whenever you have it), edit, or remove. This is the fastest way to do the initial
setup: open the app and enter the property numbers from the property manager's list.

The list is stored in `data/properties.json`, which maps the short number written
on receipts to a full address:

```json
{ "3445": { "address": "3445 Scenic Drive SE, Auburn WA 98198", "owner": null, "notes": null } }
```

You can still edit this file by hand if you prefer (e.g. paste a whole list at
once). The known numbers are fed to the AI when it reads a receipt, so it snaps
the handwritten number to a real property. If a receipt's number isn't on the
list, the receipt is flagged for review rather than filed under a made-up
property — so keep the list current.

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

## Where everything lives

```
data/properties.json              property registry (number -> address, status)
data/categories.json              category list + aliases + catch-all
data/receipts/<prop>/<year>.json  one JSON file per property per year
data/rent/<prop>/<year>.json      monthly rent payments per property per year
images/processed/                 archived scans + previews
images/failed/                    scans that errored (e.g. unreadable) — reprocess from here
logs/app.log                      service logs
.env                              config + OpenAI key
docs/screenshots/                 UI screenshots (regenerate: ./venv/bin/python tools/screenshots.py)
```

All data is plain local JSON — easy to back up, no cloud, no database.

## Tests

The money math (amount parsing + per-property/per-category/year totals, and the
Excel summary) is covered by tests. They run against a throwaway temp folder, so
they never touch real receipts:

```bash
./venv/bin/python -m unittest discover -s tests
```

## Configuration (`.env`)

| Key | Default | Notes |
|-----|---------|-------|
| `OPENAI_API_KEY` | — | required |
| `OPENAI_MODEL` | `gpt-4o` | vision-capable model |
| `WATCH_DIR` | `~/PropertyReceipts/inbox` | folder watched for scans |
| `CONSENSUS_RUNS` | `3` | times each receipt is read |
| `WEB_PORT` | `5000` | local UI port |
| `NOTIFY` | `true` | Mac notifications on/off |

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
