#!/usr/bin/env python3
"""
Download all PDF reports from the Croton Free Library reports listing, following
pagination in nav.pager and saving files under library/<document-type>/.

Usage:
    python download_croton_library_reports.py

- Uses the same /reports URL with each Type filter from the page
  (field_mr_type_target_id[]) so files land in folders that match the site's
  categories (annual_budgets, board_minutes, other_documents, …).
- For each filtered listing, follows pagination by taking the maximum page
  index from nav.pager (including the Last page link) and fetching every page
  in that range—so all numbered pager targets are covered without relying on
  urljoin (which would drop filter query parameters).
- Saves PDFs under ./library/<snake_case_type>/ and records downloads in
  ./library/.manifest.json to skip re-downloads.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse, urljoin

import requests
from bs4 import BeautifulSoup

BASE_URL = "https://www.crotonfreelibrary.org"
REPORTS_URL = f"{BASE_URL}/reports"
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
OUTPUT_DIR = os.path.join(SCRIPT_DIR, "library")
MANIFEST_PATH = os.path.join(OUTPUT_DIR, ".manifest.json")

# Exposed form on /reports: field_mr_type_target_id[] option values -> library subdir (snake_case)
TYPE_TID_TO_SUBDIR = {
    134: "annual_budgets",
    135: "annual_meetings",
    133: "annual_reports",
    131: "board_agendas",
    132: "board_minutes",
    136: "other_documents",
}

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36",
}


def sanitize_filename(name: str) -> str:
    """Turn a document title into a safe filename ending in .pdf."""
    name = name.strip()
    name = re.sub(r'[<>:"/\\|?*]', "", name)
    name = re.sub(r"\s+", " ", name)
    if not name.lower().endswith(".pdf"):
        name += ".pdf"
    return name


def load_manifest(path: str) -> dict:
    """Load the manifest of already-downloaded PDF URLs, or {} if none exists."""
    if os.path.exists(path):
        with open(path) as f:
            return json.load(f)
    return {}


def save_manifest(manifest: dict, path: str) -> None:
    """Persist the manifest to disk as indented JSON."""
    with open(path, "w") as f:
        json.dump(manifest, f, indent=2)


def get_soup(url: str, session: requests.Session) -> BeautifulSoup:
    """Fetch *url* and return its parsed BeautifulSoup document."""
    resp = session.get(url, headers=HEADERS, timeout=30)
    resp.raise_for_status()
    return BeautifulSoup(resp.text, "html.parser")


def merge_pager_href(current_url: str, href: str) -> str:
    """Resolve a pager relative href (?page=N) without dropping existing query params."""
    cur = urlparse(current_url)
    if href.startswith("?"):
        merged = urlparse(href)
    else:
        merged = urlparse(urljoin(current_url, href))
    qs_cur = parse_qs(cur.query)
    qs_merged = parse_qs(merged.query)
    qs_cur.update(qs_merged)
    pairs: list[tuple[str, str]] = []
    for key, vals in qs_cur.items():
        for v in vals:
            pairs.append((key, v))
    new_query = urlencode(pairs, doseq=True)
    return urlunparse((cur.scheme, cur.netloc, cur.path, "", new_query, ""))


def listing_url_for_type(tid: int) -> str:
    """Build the /reports listing URL filtered to a single type id."""
    q = urlencode([("field_mr_type_target_id[]", str(tid))])
    return f"{REPORTS_URL}?{q}"


def max_page_from_pager(soup: BeautifulSoup, page_url: str) -> int:
    """Return the highest ?page= index linked in nav.pager, or 0 if unpaged."""
    pager = soup.select_one("nav.pager")
    if not pager:
        return 0
    max_p = 0
    for a in pager.select("a[href]"):
        merged = merge_pager_href(page_url, a["href"])
        q = parse_qs(urlparse(merged).query)
        if "page" in q:
            try:
                max_p = max(max_p, int(q["page"][0]))
            except ValueError:
                continue
    return max_p


def all_listing_page_urls(session: requests.Session, first_page_url: str) -> list[str]:
    """First page of a listing + every page index 1..N from nav.pager (via max page link)."""
    soup = get_soup(first_page_url, session)
    max_p = max_page_from_pager(soup, first_page_url)
    base = urlparse(first_page_url)
    qs_base = parse_qs(base.query)
    urls: list[str] = []
    for p in range(max_p + 1):
        qs = {k: v[:] for k, v in qs_base.items()}
        qs["page"] = [str(p)]
        pairs: list[tuple[str, str]] = []
        for key, vals in qs.items():
            for v in vals:
                pairs.append((key, v))
        new_query = urlencode(pairs, doseq=True)
        urls.append(urlunparse((base.scheme, base.netloc, base.path, "", new_query, "")))
    return urls


def find_document_links(soup: BeautifulSoup) -> list[tuple[str, str]]:
    """Return (title, absolute pdf url) for each row with a View Document link."""
    results: list[tuple[str, str]] = []
    for a in soup.find_all("a", string=lambda s: s and "View Document" in s, href=True):
        title = None
        tr = a.find_parent("tr")
        if tr:
            tds = tr.find_all("td")
            if tds:
                title = tds[0].get_text(strip=True)
        if not title:
            prev = a.find_previous(string=True)
            if prev:
                title = prev.strip()
        if not title:
            title = "Untitled"
        pdf_url = urljoin(f"{BASE_URL}/", a["href"])
        results.append((title, pdf_url))
    return results


def download_pdf(session: requests.Session, url: str, filepath: str) -> bool:
    """Stream a single PDF to *filepath*. Returns True on success."""
    try:
        resp = session.get(url, headers=HEADERS, timeout=60, stream=True)
        resp.raise_for_status()
        with open(filepath, "wb") as f:
            for chunk in resp.iter_content(chunk_size=8192):
                f.write(chunk)
        return True
    except requests.RequestException as e:
        print(f"  ERROR downloading {url}: {e}")
        return False


def main() -> None:
    """Download every library report type into library/<subdir>/.

    Iterates the type filters in TYPE_TID_TO_SUBDIR, walks each filtered
    listing's pagination, downloads any PDFs not already in the manifest, and
    records each new download so re-runs skip it.
    """
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    manifest = load_manifest(MANIFEST_PATH)
    session = requests.Session()
    total_new = 0

    for tid, subdir in TYPE_TID_TO_SUBDIR.items():
        first_url = listing_url_for_type(tid)
        print(f"Type tid={tid} -> {subdir}: discovering pages from {first_url}")
        try:
            page_urls = all_listing_page_urls(session, first_url)
        except requests.RequestException as e:
            print(f"  ERROR listing pages: {e}")
            continue

        for page_url in page_urls:
            print(f"  Fetching: {page_url}")
            try:
                soup = get_soup(page_url, session)
            except requests.RequestException as e:
                print(f"    ERROR: {e}")
                continue

            doc_links = find_document_links(soup)
            print(f"    Found {len(doc_links)} document(s).")
            section_dir = os.path.join(OUTPUT_DIR, subdir)
            os.makedirs(section_dir, exist_ok=True)

            for title, pdf_url in doc_links:
                pdf_id = pdf_url
                if pdf_id in manifest:
                    print(f"    Skip (manifest): {title[:60]}...")
                    continue

                filename = sanitize_filename(title)
                filepath = os.path.join(section_dir, filename)
                if os.path.exists(filepath):
                    base, ext = os.path.splitext(filepath)
                    n = 2
                    while os.path.exists(f"{base} ({n}){ext}"):
                        n += 1
                    filepath = f"{base} ({n}){ext}"

                print(f"    Downloading: {os.path.basename(filepath)}")
                if download_pdf(session, pdf_url, filepath):
                    manifest[pdf_id] = os.path.relpath(filepath, OUTPUT_DIR)
                    save_manifest(manifest, MANIFEST_PATH)
                    total_new += 1
                time.sleep(0.5)

    print(f"Done. New downloads: {total_new}. Manifest: {MANIFEST_PATH}")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("Interrupted.", file=sys.stderr)
        sys.exit(130)
