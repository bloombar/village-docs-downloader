# Village Docs

Tools for building a searchable corpus of public documents from a local
municipality — the Village of Croton-on-Hudson, its boards and committees, and
the Croton Free Library.

## What this project does

Local government generates a lot of public record — board and committee
minutes, resolutions, budgets, comprehensive plans, zoning code — but it is
scattered across paginated websites and document portals, one PDF at a time.
This repository automates collecting that material and preparing it for
analysis:

1. **Download.** The scripts here scrape public document portals
   ([eCode360](https://ecode360.com/) and the
   [Croton Free Library reports page](https://www.crotonfreelibrary.org/reports))
   and save every PDF locally, one directory per body (Board of Trustees,
   Planning Board, Zoning Board of Appeals, etc.). A per-directory manifest
   tracks what has already been fetched so runs are resumable.

2. **Merge.** `merge_pdfs.py` compiles the many small PDFs in each directory
   into a handful of large volumes (by year, by decade, or all-in-one),
   splitting anything that grows past a size cap.

3. **Analyze.** The merged volumes are uploaded to
   [Google NotebookLM](https://notebooklm.google.com/), which caps how many
   sources a notebook can hold — merging hundreds of individual minutes into a
   few volumes is what makes the corpus fit. NotebookLM is then used to search
   the documents and surface insights.

High-level findings from that analysis are kept as personal write-ups in
`notes/` (not tracked in this repository).

### What's in version control

Only the tooling — the three scripts, this README, and `.gitignore` — is
tracked. The downloaded PDFs, the merged `compiled/` volumes, and the
`.manifest.json` files are all reproducible by re-running the scripts, so they
are git-ignored (see `.gitignore`). The manually-gathered source PDFs under
`comprehensive-plans/` and `zoning-code/` are the exception: no script can
regenerate them, so they remain tracked.

## Setup

Use Python 3.10+ (type hints use modern syntax). Dependencies are not pinned in-repo; install what each script needs:

| Script | Dependencies |
|--------|----------------|
| `download_croton_library_reports.py` | `requests`, `beautifulsoup4` |
| `merge_pdfs.py` | `pypdf` |
| `download_bot_minutes.py` | `requests` |

Example:

```bash
cd /path/to/village-docs
python3 -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install requests beautifulsoup4 pypdf
```

Run scripts with `python scriptname.py` or `./scriptname.py` if executable.

---

## `download_croton_library_reports.py`

Downloads PDFs listed on the Croton Free Library **Documents & Reports** page ([crotonfreelibrary.org/reports](https://www.crotonfreelibrary.org/reports)), walking every paginated page for each document **Type** filter (Annual Budgets, Board Minutes, etc.).

### Usage

```bash
python download_croton_library_reports.py
```

There are **no command-line arguments**.

### Behavior

- For each taxonomy type (`field_mr_type_target_id[]` on the site), builds the filtered `/reports` URL, reads **`nav.pager`** to find the highest page index (including **Last »**), then requests every page from `page=0` through that maximum so filter query parameters are preserved.
- Saves files under **`library/<subdir>/`** using snake_case folder names:

  | Site label | Directory |
  |------------|-----------|
  | Annual Budgets | `annual_budgets` |
  | Annual Meetings | `annual_meetings` |
  | Annual Reports | `annual_reports` |
  | Board Agendas | `board_agendas` |
  | Board Minutes | `board_minutes` |
  | Other Documents | `other_documents` |

- Filenames come from the table **Title** column (sanitized, always `.pdf`).
- Tracks completed downloads in **`library/.manifest.json`** (keyed by PDF URL). Already-downloaded URLs are skipped.
- Sleeps **0.5 seconds** between PDF downloads.
- **Ctrl+C** exits with code **130** after printing `Interrupted.`

### Output

- **Directory:** `library/` (next to the script).
- **Manifest:** `library/.manifest.json`

---

## `merge_pdfs.py`

Merges PDFs inside one or more **category directories** into **`compiled/`** subfolders, optionally splitting very large outputs.

### Usage

```text
python merge_pdfs.py [directory] [year|decade|all] [--max-size MB]
```

### Arguments and options

| Part | Meaning |
|------|---------|
| `directory` | Optional. If omitted, the script processes **every immediate subdirectory of the current working directory** that contains at least one `.pdf` file (hidden directories, starting with `.`, are ignored). If provided, only that directory is processed (must exist). |
| `year` \| `decade` \| `all` | Optional **mode** (default: **`all`**). Can appear before or after `directory` in the sense that the parser treats any token equal to `year`, `decade`, or `all` (case-insensitive) as the mode; the other non-flag token is the directory. |
| `--max-size MB` | Optional. Maximum output file size in **megabytes** before the merged PDF is split into parts (default: **100**). The flag must be followed by an integer. This flag may appear anywhere among the arguments; it is stripped first, then the remaining tokens are interpreted as directory and mode. |

### Modes

| Mode | What gets merged | Files without a parseable year in the filename |
|------|------------------|-----------------------------------------------|
| **`all`** (default) | One PDF per category directory (or one per specified directory) containing **all** `.pdf` files in that folder, ordered by inferred date where possible | **Included** in the merge |
| **`year`** | One PDF per calendar year (year taken from the filename) | **Excluded** (listed in a warning) |
| **`decade`** | One PDF per decade label (`1990s`, `2000s`, …) | **Excluded** (listed in a warning) |

Year detection uses patterns in the filename (e.g. `MM-DD-YYYY`, six-digit `MMDDYY`, or a standalone `19xx`/`20xx`). See `extract_year()` in the script for details.

### Output

- For each processed source directory `SRC`, merged files are written to **`SRC/compiled/`**.
- Output names are derived from a **common prefix** of the input filenames plus `Complete.pdf` in `all` mode, or plus the year/decade key otherwise (e.g. `…2024.pdf`, `…2000s.pdf`). If no prefix is inferred, names like `Complete.pdf` or `2024.pdf` are used.
- If a merged file exceeds `--max-size`, it is split into `… Part 1.pdf`, `… Part 2.pdf`, etc., and the original oversized file is removed.

### Examples

```bash
# From a folder that directly contains category subfolders (each with PDFs):
python merge_pdfs.py

# Only the Croton library categories (PDFs live under library/*/, not library/ itself):
cd library && python ../merge_pdfs.py

# Single category, default mode all and default 100 MB:
python merge_pdfs.py library/board_minutes

# By calendar year, 200 MB cap before splitting:
python merge_pdfs.py library/board_minutes year --max-size 200

# All categories in CWD, by decade:
python merge_pdfs.py decade

# Only --max-size (all discoverable categories, all mode):
python merge_pdfs.py --max-size 150
```

### Notes

- Only files ending in **`.pdf`** (case-insensitive) in the **top level** of each category directory are merged; subfolders inside a category are not scanned.
- **`compiled/`** is created or reused; re-running overwrites/regenerates merged outputs for that run.
- If **`year`** or **`decade`** is used and no file yields a year, you may see a warning and **“No PDF files with recognizable dates found.”** and no merge for that directory.

---

## `download_bot_minutes.py`

Downloads public-document **PDFs** from **eCode360** for a given documents page URL (Croton-on-Hudson uses customer id `CR0035` in the examples below; other municipalities use their own paths).

### Usage

```bash
python download_bot_minutes.py URL
```

Exactly **one** argument is required: the **full documents page URL** (quoted if it contains `&` or spaces).

There are **no other flags or modes**.

### URL shapes

1. **Category filter** — URL includes `?category=...` (e.g. Board of Trustees minutes only):

   ```bash
   python download_bot_minutes.py 'https://ecode360.com/CR0035/documents/Minutes?category=Board%20Of%20Trustees'
   python download_bot_minutes.py 'https://ecode360.com/CR0035/documents/Minutes?category=Planning%20Board'
   ```

2. **Section / whole type** — same documents area but **no** `category=` query; the path segment after `/documents/` names the type (e.g. `Resolutions`, `Misc._Documents`):

   ```bash
   python download_bot_minutes.py 'https://ecode360.com/CR0035/documents/Resolutions'
   python download_bot_minutes.py 'https://ecode360.com/CR0035/documents/Misc._Documents'
   ```

The script parses `CUSTID`, the document type segment, and optional `category` from the URL, resolves the internal **type ID** via the eCode360 API, then downloads PDFs from the API download endpoint.

### Behavior

- **Category URL:** Downloads only PDFs in that category; output goes to **`./<slug>/`** where `slug` is derived from the category name (lowercase, non-alphanumeric → hyphens).
- **No category:** Downloads all PDFs for that document type; output goes to **`./<slug>/`** derived from the type name. Files are prefixed with **`"<Section> - "`** when the API provides a section/category title (so mixed sections don’t collide).
- **`./<slug>/.manifest.json`** records document IDs already downloaded; re-runs skip those.
- **0.5 second** delay between downloads.

### Output

- **Directory:** next to the script, e.g. `board-of-trustees/`, `planning-board/`, `resolutions/`, etc.
- **Manifest:** `<output-dir>/.manifest.json`

---

## Quick reference

| Script | CLI summary |
|--------|-------------|
| `download_croton_library_reports.py` | No arguments |
| `merge_pdfs.py` | `[dir] [year\|decade\|all] [--max-size MB]` |
| `download_bot_minutes.py` | `URL` |
