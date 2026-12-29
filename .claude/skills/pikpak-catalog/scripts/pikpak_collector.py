"""List every file (name, size, link) under PikPak public share links.

Settings come from .env in the current folder (template: assets/env.example).

All listings come from PikPak's API using a personal access token
(PIKPAK_TOKEN). A missing, expired or rejected token stops the run with exit
code 2 and leaves earlier output untouched. Only listings are read; no file is
downloaded or changed.

Runs are incremental. The API has no time filter, and a folder's modified time
alone misses changes, so each folder's (modified time, item count, total size)
is compared with the previous run (output/state.json); only folders where one
of them differs are listed again. The totals cover all nested content. A change
that alters none of them (e.g. only renaming a file) is not noticed: set
PIKPAK_FULL=true to list everything again.

Exit codes: 0 complete, 1 something could not be listed, 2 token problem.
"""

import base64
import csv
import json
import os
import re
import sys
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import datetime
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests
from dotenv import load_dotenv

SITE = "https://mypikpak.com/s/"
API = "https://api-drive.mypikpak.com/drive/v1/"
HERE = Path.cwd()  # the user's working folder: .env, output and database live there
FIELDS = ["name", "size_bytes", "size", "link", "folder_path", "share_title",
          "modified_time", "hash", "file_id", "share_id", "source_url"]


class CollectError(Exception):
    """A share or folder could not be listed reliably."""


class TokenError(Exception):
    """PIKPAK_TOKEN is missing, expired or rejected; the whole run must stop."""


# ----------------------------------------------------------------------- HTTP

_local = threading.local()


def get(url, **kwargs):
    """GET with retries for temporary failures; connections are reused per thread."""
    if not hasattr(_local, "session"):
        _local.session = requests.Session()
    headers = {"User-Agent": "Mozilla/5.0", **kwargs.pop("headers", {})}
    for attempt in range(4):
        try:
            r = _local.session.get(url, headers=headers, timeout=45, **kwargs)
            if r.status_code != 429 and r.status_code < 500:
                return r
            problem = f"HTTP {r.status_code}"
        except requests.RequestException as e:
            problem = type(e).__name__
        if attempt < 3:
            time.sleep(2 ** attempt)
    raise CollectError(f"request failed: {problem}")


class Api:
    def __init__(self, token):
        self.token = token

    def call(self, path, **params):
        r = get(API + path, params=params, allow_redirects=False,
                headers={"Authorization": f"Bearer {self.token}"})
        try:
            data = r.json()
        except ValueError:
            data = {}
        error = data.get("error") or ""
        if r.status_code in (401, 403) or error in ("unauthenticated", "captcha_invalid"):
            raise TokenError(f"PikPak rejected PIKPAK_TOKEN ({error or f'HTTP {r.status_code}'})")
        status = data.get("share_status")
        if r.status_code != 200 or status != "OK":
            raise CollectError(f"PikPak answered: {error or status or f'HTTP {r.status_code}'}")
        return data

    def _pages(self, path, **params):
        """Yield every page of a listing."""
        page_token = ""
        while True:
            page = self.call(path, limit=100, page_token=page_token, **params)
            yield page
            following = page.get("next_page_token") or ""
            if not following:
                return
            if following == page_token:
                raise CollectError("pagination did not advance")
            page_token = following

    def share(self, share_id):
        """Return (title, pass_code_token, top-level entries) of a share."""
        pages = list(self._pages("share", share_id=share_id))
        items = {f["id"]: f for p in pages for f in p.get("files") or []}
        return pages[0].get("title") or share_id, pages[0].get("pass_code_token") or "", items

    def folder(self, share_id, folder_id, pass_code_token):
        """Return {id: entry} of a folder's direct children."""
        items = {}
        for page in self._pages("share/detail", share_id=share_id, parent_id=folder_id,
                                pass_code_token=pass_code_token):
            items.update((f["id"], f) for f in page.get("files") or [])
        if any(f["parent_id"] != folder_id for f in items.values()):
            raise CollectError("listing contains entries of another folder")
        return items


def check_token(raw):
    """Clean and pre-check the token; return it."""
    token = re.sub(r"^(authorization:\s*)?(bearer\s+)?", "", raw.strip(), flags=re.I)
    if not token:
        raise TokenError("PIKPAK_TOKEN is empty")
    try:
        payload = token.split(".")[1]
        expires = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))["exp"]
        day = datetime.fromtimestamp(expires).strftime("%Y-%m-%d")
    except (IndexError, KeyError, TypeError, ValueError, OSError, OverflowError):
        return token  # not a readable JWT; the API decides
    if expires <= time.time():
        raise TokenError(f"PIKPAK_TOKEN expired on {day}")
    print(f"token valid until {day}")
    return token


# ----------------------------------------------------------------------- links

def resolve(url):
    """Turn a share link, or a Google redirect to one, into (share_id, path ids)."""
    for _ in range(5):
        u = urlparse(url)
        host = (u.hostname or "").lower()
        if host in ("mypikpak.com", "www.mypikpak.com"):
            parts = [p for p in u.path.split("/") if p]
            if len(parts) < 2 or parts[0] != "s":
                raise CollectError(f"not a share link: {url}")
            return parts[1], parts[2:]
        if not re.fullmatch(r"(www\.)?google\.[a-z.]+", host):
            raise CollectError(f"unsupported link: {url}")
        r = get(url, allow_redirects=False)
        if "Location" not in r.headers:
            raise CollectError("Google link did not redirect (expired?)")
        url = urljoin(url, r.headers["Location"])
    raise CollectError("too many redirects")


def locate(url, last_id):
    """Return the path [{id, name}, ...] of the folder a share link points at.

    Links use encoded ids that the API does not accept; the share page's
    embedded data has the real ones.
    """
    r = get(url)
    r.encoding = "utf-8"
    m = re.search(r'id="__NUXT_DATA__"[^>]*>(.*?)</script>', r.text, re.S)
    if not m:
        raise CollectError("cannot read the folder id from the share page (layout changed?)")
    data = json.loads(m.group(1))  # flat array; containers refer to values by index
    path = []
    for x in data:
        if isinstance(x, dict) and "share_status" in x and "files" in x and "next_page_token" not in x:
            path = [{k: data[data[i][k]] for k in ("id", "name")} for i in data[x["files"]] or []]
            break
    # PikPak silently shows the share's root for an unknown folder.
    if not path or (last_id.startswith("VP") and path[-1]["id"] != last_id):
        raise CollectError("folder in the link does not exist")
    return path


# -------------------------------------------------------------------- crawling

def is_folder(f):
    return f["kind"].endswith("folder")


def signature(f):
    """Values that change when anything is added to or removed from a folder."""
    p = f.get("params") or {}
    values = [f.get("modified_time"), p.get("total_count"), p.get("total_size")]
    return None if None in values else values


def slim(f):
    """The parts of an entry that are needed again on the next run."""
    p = f.get("params") or {}
    return {**{k: f.get(k) for k in ("id", "name", "kind", "parent_id", "size", "modified_time", "hash")},
            "params": {k: p[k] for k in ("total_count", "total_size") if k in p}}


def human(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.2f} {unit}"
        n /= 1024
    return f"{n:.2f} TB"


def crawl(source_url, api, workers, scope, state):
    """Return (rows, summary, folders) for one link.

    state is {share_id: {folder_id: {"signature", "children"}}} of the last run;
    folders has the same form for this share as it is now.
    """
    share_id, ids = resolve(source_url)
    title, pass_token, start = api.share(share_id)
    if scope == "share":
        ids = []
    target = SITE + "/".join([share_id] + ids)
    prefix = ""
    if ids:
        path = locate(target, ids[-1])
        siblings = api.folder(share_id, path[-2]["id"], pass_token) if len(path) > 1 else start
        entry = siblings.get(path[-1]["id"])
        if entry is None:
            raise CollectError("cannot locate the linked item; open its parent folder "
                               "and use the full link from there")
        start = {entry["id"]: entry}
        prefix = "".join(c["name"] + "/" for c in path[:-1])
    print(f"\n[{title}]\n  {target}")

    rows, errors, items, total = [], [], 0, 0
    known, folders, fetched = state.get(share_id, {}), {}, 0

    def children_of(f):
        """Return (children, whether they had to be fetched)."""
        old, sig = known.get(f["id"]), signature(f)
        if old and sig and old["signature"] == sig:
            return old["children"], False
        found = api.folder(share_id, f["id"], pass_token)
        return [slim(c) for c in found.values()], True

    def add_file(f, path):
        size = int(f.get("size") or 0)
        rows.append({"name": f["name"], "size_bytes": size, "size": human(size),
                     "link": f"{SITE}{share_id}/{f['id']}", "folder_path": path,
                     "share_title": title, "modified_time": f.get("modified_time") or "",
                     "hash": f.get("hash") or "", "file_id": f["id"], "share_id": share_id,
                     "source_url": source_url})
        return size

    top = [f for f in start.values() if is_folder(f)]
    for f in start.values():
        if not is_folder(f):
            add_file(f, prefix.rstrip("/"))

    pool, done = ThreadPoolExecutor(workers), 0
    try:
        running = {pool.submit(children_of, f): (f, prefix + f["name"]) for f in top}
        while running:
            finished, _ = wait(running, return_when=FIRST_COMPLETED)
            for fut in finished:
                folder, path = running.pop(fut)
                done += 1
                try:
                    children, was_fetched = fut.result()
                except CollectError as e:
                    errors.append({"folder_path": path, "link": f"{SITE}{share_id}/{folder['id']}", "error": str(e)})
                    print(f"  ! {path}: {e}", flush=True)
                    continue
                fetched += was_fetched
                folders[folder["id"]] = {"signature": signature(folder), "children": children}
                items += len(children)
                for f in children:
                    if is_folder(f):
                        running[pool.submit(children_of, f)] = (f, f"{path}/{f['name']}")
                    else:
                        total += add_file(f, path)
                if was_fetched and fetched % 50 == 0:
                    print(f"  {fetched} folders fetched, {len(running)} queued, {len(rows)} files", flush=True)
    finally:
        pool.shutdown(cancel_futures=True)

    # Compare with the totals PikPak declares for the starting folders. Its item
    # count includes subfolders, but not the starting folders themselves.
    declared = matches = None
    params = [f.get("params") or {} for f in top]
    if top and all("total_count" in p and "total_size" in p for p in params):
        declared = {"items": sum(int(p["total_count"]) for p in params),
                    "bytes": sum(int(p["total_size"]) for p in params)}
        matches = declared == {"items": items, "bytes": total}
        if not matches and not errors and fetched < done:
            print("  totals differ from PikPak's; listing this link again in full")
            return crawl(source_url, api, workers, scope, {})

    rows.sort(key=lambda r: (r["folder_path"], r["name"]))
    size = sum(r["size_bytes"] for r in rows)
    print(f"  => {done} folders ({fetched} fetched, {done - len(errors) - fetched} unchanged), "
          f"{len(rows)} files, {human(size)}")
    if declared:
        print(f"     PikPak's own totals: {'match' if matches else 'DIFFERENT'} "
              f"({items}/{declared['items']} items incl. subfolders, "
              f"{total}/{declared['bytes']} bytes)")
    return rows, {"source_url": source_url, "resolved_url": target, "title": title,
                  "folders": done, "folders_fetched": fetched, "files": len(rows), "bytes": size, "size": human(size),
                  "declared_by_pikpak": declared, "matches_declared": matches, "errors": errors}, {share_id: folders}


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    load_dotenv(HERE / ".env")
    urls = list(dict.fromkeys(re.findall(r"https?://[^\s,]+", os.getenv("PIKPAK_URLS", ""))))
    if not urls:
        sys.exit(f"No links: set PIKPAK_URLS in {HERE / '.env'} (template: assets/env.example)")
    scope = os.getenv("PIKPAK_SCOPE", "folder").strip().lower()
    if scope not in ("folder", "share"):
        sys.exit("PIKPAK_SCOPE must be 'folder' or 'share'")
    workers = max(1, min(8, int(os.getenv("PIKPAK_WORKERS", "6"))))

    out = HERE / os.getenv("PIKPAK_OUTPUT_DIR", "output")
    state_file, state = out / "state.json", {}
    if os.getenv("PIKPAK_FULL", "false").strip().lower() != "true":
        try:
            state = json.loads(state_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass  # first run, or unreadable: list everything

    rows, summaries, failed, current = [], [], False, {}
    try:
        api = Api(check_token(os.getenv("PIKPAK_TOKEN", "")))
        for url in urls:
            try:
                found, summary, folders = crawl(url, api, workers, scope, state)
                rows += found
                for share_id, listed in folders.items():
                    current.setdefault(share_id, {}).update(listed)
            except CollectError as e:
                summary = {"source_url": url, "errors": [{"error": str(e)}]}
                print(f"\n! {url}\n  {e}")
            failed |= bool(summary["errors"])
            summaries.append(summary)
    except TokenError as e:
        print(f"\nTOKEN ERROR: {e}\n請到 PikPak 重新產生 token，更新 .env 的 PIKPAK_TOKEN 後再執行。"
              "（本次未寫入任何輸出）", file=sys.stderr)
        sys.exit(2)

    out.mkdir(parents=True, exist_ok=True)
    with open(out / "files.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, FIELDS)
        w.writeheader()
        w.writerows(rows)
    for name, content in (("files.json", rows), ("summary.json", summaries)):
        (out / name).write_text(json.dumps(content, ensure_ascii=False, indent=1), encoding="utf-8")
    draft = state_file.with_suffix(".tmp")
    draft.write_text(json.dumps({**state, **current}, ensure_ascii=False), encoding="utf-8")
    draft.replace(state_file)
    print(f"\n{len(rows)} files -> {out / 'files.csv'}")
    if failed:
        sys.exit("INCOMPLETE: something could not be listed, see errors in summary.json")


if __name__ == "__main__":
    main()
