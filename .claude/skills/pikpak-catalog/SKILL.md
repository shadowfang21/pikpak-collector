---
name: pikpak-catalog
description: 列出 PikPak 分享連結（mypikpak.com/s/...，或轉址到它的 Google 連結）下所有子資料夾的檔案名稱、大小、連結，並從檔名取出番號、查本機資料庫，去重後整理成 Excel（作品、女優、系列、片商）。Use this skill whenever the user gives PikPak share links, or asks to list, crawl, refresh, deduplicate, summarise or organise PikPak files, look up 番號 / JAV codes for a file list, or mentions PIKPAK_TOKEN, files.csv or catalog.xlsx, even if they do not name the skill.
---

# PikPak catalog

Three scripts, run in order from the user's working folder. That folder holds
`.env`, the database and `output/`; the skill folder holds only code.

| Step | Script | Needs | Writes to `output/` |
|---|---|---|---|
| 1. List files | `scripts/pikpak_collector.py` | network, `PIKPAK_TOKEN` | `files.csv`, `files.json`, `summary.json`, `state.json` |
| 2. Refresh the database | `scripts/update_database.py` | network, `curl` | `PIKPAK_DB` in the working folder, not `output/` |
| 3. Look up and organise | `scripts/summarize.py` | step 1's `files.json`, `PIKPAK_DB` (offline) | `catalog.xlsx`, `unique_files.csv` |

Only listings are read. No script downloads or changes PikPak files.

## Setup

1. `python -m pip install -r <skill>/scripts/requirements.txt`
2. If the working folder has no `.env`, copy `<skill>/assets/env.example` there as
   `.env`. If it has one, edit only the lines that need to change.
3. Put the links in `PIKPAK_URLS`, one per line inside the quotes.
4. Ask the user to fill in `PIKPAK_TOKEN` themselves. The token can also write and
   delete files, so do not ask for it in chat, print it, or display `.env`. To see
   whether it is set, check only that the value is non-empty.
5. `PIKPAK_DB` is where step 2 keeps the database (about 400 MB). It is built from
   R18.dev's official dump, published every Tuesday (about 270 MB to download).

## Run

```powershell
python <skill>/scripts/pikpak_collector.py
python <skill>/scripts/update_database.py
python <skill>/scripts/summarize.py
```

Run them from the working folder. Step 1 can take a few minutes for a large share,
so run it in the background.

Settings can be overridden for one run through environment variables of the same name:

- `PIKPAK_SCOPE`: `folder` lists the folder the link points at, `share` the whole
  share. A link can point at a small subfolder, so when a result is surprisingly
  small, tell the user which folder it was and offer `share`.
- `PIKPAK_FULL=true`: list everything again. Normally only folders whose modified
  time, item count or total size changed are fetched. Changes that alter none of
  these, such as a rename, go unnoticed without a full run.

## Reading the result

**Step 1 exit codes:** 0 complete; 1 a link or folder failed (see `errors` in
`summary.json`), so call the list incomplete; 2 token missing, expired or rejected.
On 2 nothing was written: tell the user to renew the token and stop. Do not look for
another way to get the listing; the user wants to know when the token has failed.

The script compares its totals with PikPak's own. Report `match`, and point out
`DIFFERENT`. PikPak's item count includes subfolders, so it is higher than the
number of files.

**Step 2:** downloads only when R18.dev has a newer dump; `UPDATE FAILED` leaves the
old database in place, so step 3 can still run. Say that its data is older.

**Step 3:** only the code comes from the file name; everything else comes from the
database. Codes not found are on the sheet 查無資料. Leave them there rather than
guessing titles or actresses from file or folder names, which are too inconsistent.
Report the hit rate from the 總覽 sheet.

- `DATABASE ERROR ... 格式與預期不同` lists the missing columns and existing tables.
  Adapt `NEEDED` and the queries in `summarize.py` to the real schema.
- A 備註 about several makers means the code is ambiguous and needs the user's check.
- Files with the same hash are one video. Different hashes under one code are kept
  as versions; which to keep is the user's decision.
- Close `catalog.xlsx` in Excel before running step 3 again.

## Limits

- If a site is blocked by the network (for example a company filter), say so and
  stop. Do not work around the block or keep probing connections.
- The database covers titles sold on DMM/FANZA. MGS-only codes (259LUXU, 300MIUM,
  200GANA, SIRO, 390JAC ...) are mostly absent, and a newer dump does not add them.
- Shares that need a passcode are not supported.
