"""Organise output/files.json by looking up each file's code in a local database.

Run after pikpak_collector.py, in the same folder (it reads the same .env).
Works offline and writes output/catalog.xlsx and output/unique_files.csv.

Only the code (e.g. SSIS-001) is taken from a file name. Title, actresses,
series, maker and date all come from the database, a SQLite copy of the public
R18.dev dump (PIKPAK_DB in .env, built by update_database.py). Codes it does not have are listed separately;
nothing is guessed from file or folder names.
"""

import csv
import json
import os
import re
import sqlite3
import sys
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

from dotenv import load_dotenv
from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

HERE = Path.cwd()  # the user's working folder: .env, output and database live there
MIN_VIDEO = 50 * 2**20  # smaller files are covers, notes or placeholders
VIDEO_EXT = {".mp4", ".mkv", ".avi", ".wmv", ".mov", ".ts", ".m4v"}


# ----------------------------------------------------------------------- codes

CODE = r"(\d{0,3}[A-Za-z]{2,10}|[A-Za-z]\d{2})"
AT_START = re.compile(rf"\W*{CODE}[-_ ]?(\d{{2,5}})(?!\d)")
ANYWHERE = re.compile(r"(?<![A-Za-z0-9])(\d{0,3}[A-Za-z]{2,10})-(\d{2,5})(?!\d)")
PART = re.compile(r"[\s_-]*(?:part|cd|disc)[\s_.-]*(\d{1,2})(?!\d)|-?([AB])(?![A-Za-z])|([D-H])(?=【)", re.I)


def parse_code(name):
    """Return (prefix, number, part) from a file name, or None."""
    # Drop a leading site name such as "www.example.com@".
    text = re.sub(r"^[\w.]{2,20}@\s*(\[LTX\])?", "", unicodedata.normalize("NFKC", name), flags=re.I)
    m = AT_START.match(text) or ANYWHERE.search(text)
    if not m:
        return None
    p = PART.match(text[m.end():])
    part = ""
    if p:
        part = p[1].lstrip("0") if p[1] else str(ord((p[2] or p[3]).upper()) - 64)
    return m[1].upper(), int(m[2]), part


# -------------------------------------------------------------------- database

NEEDED = {
    "derived_video": {"content_id", "dvd_id", "title_ja", "title_en", "release_date", "runtime_mins",
                      "maker_id", "label_id", "series_id"},
    "derived_actress": {"id", "name_kanji", "name_romaji"},
    "derived_video_actress": {"content_id", "actress_id"},
    "derived_maker": {"id", "name_ja", "name_en"},
    "derived_label": {"id", "name_ja", "name_en"},
    "derived_series": {"id", "name_ja", "name_en"},
}


def open_database(path):
    if not path or not Path(path).is_file():
        sys.exit(f"DATABASE ERROR: 找不到資料庫 {path or '(PIKPAK_DB 未設定)'}\n"
                 "請在 .env 設定 PIKPAK_DB=r18.sqlite，並先執行 update_database.py。（本次未寫入任何輸出）")
    db = sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True)
    try:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type IN ('table','view')")}
        missing = [f"{t}.{c}" for t, cols in NEEDED.items()
                   for c in sorted(cols - {r[1] for r in db.execute(f'PRAGMA table_info("{t}")')})]
    except sqlite3.DatabaseError as e:
        sys.exit(f"DATABASE ERROR: {path} 不是可讀的 SQLite 檔（{e}）。若是 .tar.gz 請先解壓。")
    if missing:
        sys.exit("DATABASE ERROR: 資料庫格式與預期不同。\n"
                 f"缺少: {', '.join(missing)}\n實際的資料表: {', '.join(sorted(tables)) or '(無)'}")
    return db


def database_keys(dvd_id, content_id):
    """Yield (prefix, number) a database row may be looked up by, best first."""
    m = re.fullmatch(r"(\d*[A-Z]+|[A-Z]\d{2})-?(\d+)[A-Z]?", (dvd_id or "").strip().upper())
    if m:
        yield m[1], int(m[2])
    # content ids look like ssis00001, 118abp00123 or h_086jura00012
    m = re.fullmatch(r"(?:[a-z]+_)?\d*([a-z]+)(\d{3,})[a-z]*", (content_id or "").lower())
    if m:
        yield m[1].upper(), int(m[2])


def look_up(db, wanted):
    """Return {(prefix, number): work} for the wanted keys that exist."""
    found = defaultdict(dict)  # key -> {content_id: (rank, row)}
    columns = "content_id, dvd_id, title_ja, title_en, release_date, runtime_mins, maker_id, label_id, series_id"
    for row in db.execute(f"SELECT {columns} FROM derived_video"):
        for rank, key in enumerate(database_keys(row[1], row[0])):
            if key in wanted:
                rank = rank if row[1] else 1
                if row[0] not in found[key] or rank < found[key][row[0]][0]:
                    found[key][row[0]] = (rank, row)

    ids = sorted({c for rows in found.values() for c in rows})
    cast = defaultdict(list)
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        for content_id, actress, kanji, romaji in db.execute(
                "SELECT va.content_id, a.id, a.name_kanji, a.name_romaji FROM derived_video_actress va "
                "JOIN derived_actress a ON a.id = va.actress_id "
                f"WHERE va.content_id IN ({','.join('?' * len(chunk))}) ORDER BY va.rowid", chunk):
            if (actress, kanji, romaji) not in cast[content_id]:
                cast[content_id].append((actress, kanji, romaji))
    names = {t: {i: ja or en or "" for i, ja, en in db.execute(f"SELECT id, name_ja, name_en FROM derived_{t}")}
             for t in ("maker", "label", "series")}

    works = {}
    for key, rows in found.items():
        best_rank = min(rank for rank, _ in rows.values())
        rows = [row for rank, row in rows.values() if rank == best_rank]
        # The same work is often listed several times (stream, disc, rental).
        row = min(rows, key=lambda r: (not cast[r[0]], not r[2], str(r[4] or "9999"), r[0]))
        makers = {r[6] for r in rows if r[6] is not None}
        works[key] = {
            "title": row[2] or row[3] or "", "title_en": row[3] or "", "date": str(row[4] or "")[:10],
            "minutes": row[5], "maker": names["maker"].get(row[6], ""), "label": names["label"].get(row[7], ""),
            "series": names["series"].get(row[8], ""), "cast": cast[row[0]],
            "note": f"此番號有 {len(makers)} 家片商使用，請確認" if len(makers) > 1 else "",
        }
    return works


# ---------------------------------------------------------------------- output

def human(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.2f} {unit}"
        n /= 1024
    return f"{n:.2f} TB"


def add_sheet(book, title, columns, rows, link=None):
    """columns: [(header, width, number format)]; link: header of the URL column."""
    ws = book.create_sheet(title)
    ws.freeze_panes = "A2"
    for i, (_, width, _) in enumerate(columns, 1):
        ws.column_dimensions[get_column_letter(i)].width = width
    ws.auto_filter.ref = f"A1:{get_column_letter(len(columns))}{len(rows) + 1}"
    head = []
    for name, _, _ in columns:
        c = WriteOnlyCell(ws, name)
        c.font, c.fill = Font(name="Arial", bold=True, color="FFFFFF"), PatternFill("solid", fgColor="1F4E78")
        head.append(c)
    ws.append(head)
    plain, blue = Font(name="Arial", size=10), Font(name="Arial", size=10, color="0563C1", underline="single")
    for row in rows:
        cells = []
        for value, (name, _, fmt) in zip(row, columns):
            if isinstance(value, str):
                value = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", value)
            c = WriteOnlyCell(ws, value)
            if isinstance(value, str):
                c.data_type = "s"  # names come from strangers: never a formula
            c.font = plain
            if fmt:
                c.number_format = fmt
            if name == link and value:
                c.hyperlink, c.font = value, blue
            cells.append(c)
        ws.append(cells)


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    load_dotenv(HERE / ".env")
    out = HERE / os.getenv("PIKPAK_OUTPUT_DIR", "output")
    path = os.getenv("PIKPAK_DB", "").strip()
    db = open_database(HERE / path if path else "")
    try:
        files = json.loads((out / "files.json").read_text(encoding="utf-8"))
    except OSError:
        sys.exit(f"{out / 'files.json'} not found: run pikpak_collector.py first")

    # ---- duplicates: same hash = same content; files without a hash stay separate
    groups, others = {}, []
    for f in files:
        f["folder"] = f["folder_path"].split("/")[-1]
        ext = os.path.splitext(f["name"])[1].lower()
        if f["size_bytes"] < MIN_VIDEO or (re.fullmatch(r"\.[a-z0-9]{3,4}", ext) and ext not in VIDEO_EXT):
            others.append(f)
        else:
            groups.setdefault(f["hash"] or f["file_id"], []).append(f)

    # ---- codes, then the lookup
    videos = []
    for key, copies in groups.items():
        parsed = next(filter(None, (parse_code(f["name"]) for f in copies)), None)
        videos.append({"key": key, "copies": copies, "file": copies[0], "size": copies[0]["size_bytes"],
                       "parsed": parsed, "part": parsed[2] if parsed else "", "work": None, "code": ""})
    # 300MIUM-123 may be filed as MIUM-123, so digits before the letters are optional.
    options = {v["parsed"][:2]: [v["parsed"][:2], (v["parsed"][0].lstrip("0123456789"), v["parsed"][1])]
               for v in videos if v["parsed"]}
    print(f"looking up {len(options):,} codes ...", flush=True)
    works = look_up(db, {k for ks in options.values() for k in ks})
    db.close()
    for v in videos:
        if v["parsed"]:
            keys = options[v["parsed"][:2]]
            key = next((k for k in keys if k in works), keys[0])
            v["work"], v["code"] = works.get(key), f"{key[0]}-{key[1]:03d}"
    videos.sort(key=lambda v: (v["code"] == "", v["code"], v["part"].zfill(2), -v["size"]))

    # One spelling per actress id; add the id when different people share a name.
    people = {a[0]: a[1] or a[2] or str(a[0]) for w in works.values() for a in w["cast"]}
    romaji = {a[0]: a[2] or "" for w in works.values() for a in w["cast"]}
    shared = Counter(people.values())
    people = {i: f"{n} (#{i})" if shared[n] > 1 else n for i, n in people.items()}

    def cast(work):
        return "、".join(people[a[0]] for a in work["cast"])

    def tidy(v):
        """The uniform name built from the lookup result."""
        part = f" Part{v['part']}" if v["part"] else ""
        return f"{v['code']}{part} {v['work']['title']}".strip()

    # ---- sheets
    gb = lambda n: round(n / 2**30, 2)
    by_code = defaultdict(list)
    for v in videos:
        if v["code"]:
            by_code[v["code"]].append(v)
    known = {c: g for c, g in by_code.items() if g[0]["work"]}

    work_rows = []
    for code, group in known.items():
        w, parts = group[0]["work"], Counter(v["part"] for v in group)
        largest = max(group, key=lambda v: v["size"])
        work_rows.append([code, w["title"], cast(w), w["series"], w["maker"], w["label"], w["date"], w["minutes"],
                          len(parts), max(parts.values()), gb(sum(v["size"] for v in group)),
                          largest["file"]["link"], w["title_en"], w["note"]])

    def totals(names_of):
        """Rows [name, works, videos, GB] for whatever names_of(work) yields."""
        t = defaultdict(lambda: [0, 0, 0])
        for group in known.values():
            for name in names_of(group[0]["work"]):
                t[name][0] += 1
                t[name][1] += len(group)
                t[name][2] += sum(v["size"] for v in group)
        return sorted(([n, a, b, gb(c)] for n, (a, b, c) in t.items()), key=lambda r: (-r[1], str(r[0])))

    actress_rows = [[people[i], romaji[i], *rest]
                    for i, *rest in totals(lambda w: [a[0] for a in w["cast"]])]
    actress_work_rows = sorted(
        [people[a[0]], v["code"], v["part"], v["work"]["title"], v["work"]["date"], gb(v["size"]), v["file"]["link"]]
        for group in known.values() for v in group for a in v["work"]["cast"])
    video_cols = [("番號", 14, None), ("分段", 6, None), ("整理後名稱", 70, None), ("女優", 30, None),
                  ("系列", 30, None), ("片商", 20, None), ("發行日", 12, None), ("大小(GB)", 10, "0.00"),
                  ("份數", 6, None), ("連結", 40, None), ("原始檔名", 50, None), ("hash", 44, None)]
    video_rows = []
    for v in videos:
        w = v["work"]
        found = [tidy(v), cast(w), w["series"], w["maker"], w["date"]] if w else [""] * 5
        video_rows.append([v["code"], v["part"], *found, gb(v["size"]), len(v["copies"]), v["file"]["link"],
                           v["file"]["name"], v["file"]["hash"]])
    missing_rows = [[v["code"] or "(無法解析)", v["file"]["name"], gb(v["size"]), v["file"]["link"]]
                    for v in videos if not v["work"]]
    dup_rows = [[v["code"], n, len(v["copies"]), gb(f["size_bytes"]), f["name"], f["share_title"], f["folder"],
                 f["link"], v["key"]]
                for v in videos if len(v["copies"]) > 1 for n, f in enumerate(v["copies"], 1)]
    other_rows = [[f["name"], f["size"], f["folder"], f["link"]] for f in others]

    copies = sum(len(v["copies"]) for v in videos)
    total, raw = sum(v["size"] for v in videos), sum(f["size_bytes"] for v in videos for f in v["copies"])
    overview = [
        ["原始檔案數", len(files), ""],
        ["非影片檔", len(others), f"小於 {MIN_VIDEO // 2**20} MB，或副檔名不是影片"],
        ["影片檔（去重前）", copies, human(raw)],
        ["影片檔（去重後）", len(videos), human(total)],
        ["重複的份數", copies - len(videos), f"可省 {human(raw - total)}；hash 相同視為同一檔案"],
        ["不同番號", len(by_code), ""],
        ["資料庫查到的番號", len(known), f"{len(known) / max(1, len(by_code)):.1%}"],
        ["資料庫查不到的番號", len(by_code) - len(known), "見「查無資料」"],
        ["無法解析番號的影片", sum(not v["code"] for v in videos), "見「查無資料」"],
        ["女優數", len(actress_rows), "多人作品會列在每位女優下，因此加總會大於作品數"],
    ]
    count_cols = [("作品數", 9, None), ("影片數", 9, None), ("總大小(GB)", 12, "#,##0.00")]

    book = Workbook(write_only=True)
    add_sheet(book, "總覽", [("項目", 28, None), ("數量", 12, "#,##0"), ("備註", 70, None)], overview)
    add_sheet(book, "作品", [("番號", 14, None), ("片名", 70, None), ("女優", 30, None), ("系列", 30, None),
                             ("片商", 20, None), ("廠牌", 20, None), ("發行日", 12, None), ("片長(分)", 9, None),
                             ("分段數", 8, None), ("版本數", 8, None), ("總大小(GB)", 12, "0.00"),
                             ("最大檔連結", 40, None), ("英文片名", 60, None), ("備註", 36, None)],
              work_rows, "最大檔連結")
    add_sheet(book, "女優", [("女優", 28, None), ("羅馬拼音", 28, None), *count_cols], actress_rows)
    add_sheet(book, "女優×作品", [("女優", 28, None), ("番號", 14, None), ("分段", 6, None), ("片名", 70, None),
                                  ("發行日", 12, None), ("大小(GB)", 10, "0.00"), ("連結", 40, None)],
              actress_work_rows, "連結")
    add_sheet(book, "系列", [("系列", 60, None), *count_cols], totals(lambda w: [w["series"]] if w["series"] else []))
    add_sheet(book, "片商", [("片商", 40, None), *count_cols], totals(lambda w: [w["maker"]] if w["maker"] else []))
    add_sheet(book, "影片", video_cols, video_rows, "連結")
    add_sheet(book, "查無資料", [("番號", 14, None), ("原始檔名", 90, None), ("大小(GB)", 10, "0.00"),
                                 ("連結", 40, None)], missing_rows, "連結")
    add_sheet(book, "重複檔案", [("番號", 14, None), ("第幾份", 8, None), ("共幾份", 8, None),
                                 ("大小(GB)", 10, "0.00"), ("檔名", 70, None), ("分享", 34, None),
                                 ("資料夾", 40, None), ("連結", 40, None), ("hash", 44, None)], dup_rows, "連結")
    add_sheet(book, "其他檔案", [("檔名", 60, None), ("大小", 12, None), ("資料夾", 50, None), ("連結", 40, None)],
              other_rows, "連結")
    try:
        book.save(out / "catalog.xlsx")
        with open(out / "unique_files.csv", "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow([c[0] for c in video_cols])
            w.writerows(video_rows)
    except PermissionError as e:
        sys.exit(f"{e.filename} is open in another program: close it and run again")
    for name, value, note in overview:
        print(f"{name}: {value:,}  {note}")
    print(f"-> {out / 'catalog.xlsx'}")


if __name__ == "__main__":
    main()
