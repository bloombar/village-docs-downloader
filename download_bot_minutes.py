#!/usr/bin/env python3
"""Download public-document PDFs from ecode360 for a given category or section page.

Usage:
    python download_bot_minutes.py URL

Example (category):
    python download_bot_minutes.py 'https://ecode360.com/CR0035/documents/Minutes?category=Board%20Of%20Trustees'
    python download_bot_minutes.py 'https://ecode360.com/CR0035/documents/Minutes?category=Planning%20Board'

Example (section-based, no category):
    python download_bot_minutes.py 'https://ecode360.com/CR0035/documents/Resolutions'
    python download_bot_minutes.py 'https://ecode360.com/CR0035/documents/Misc._Documents'
"""

import json
import os
import re
import sys
import time
from urllib.parse import parse_qs, unquote, urlparse

import requests

BASE_URL = "https://ecode360.com"
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))


def parse_page_url(url: str) -> tuple[str, str, str | None]:
    """Extract (cust_id, doc_type_name, category) from an ecode360 documents URL.

    category is None when the URL has no ?category= parameter (section-based pages).
    """
    parsed = urlparse(url)
    # Path like /CR0035/documents/Minutes
    parts = [p for p in parsed.path.strip("/").split("/") if p]
    if len(parts) < 3 or parts[1].lower() != "documents":
        sys.exit(
            f"Error: URL path must be like /CUSTID/documents/TYPE — got {parsed.path}"
        )
    cust_id = parts[0]
    doc_type_name = unquote(parts[2])
    qs = parse_qs(parsed.query)
    category = qs.get("category", [None])[0]
    if category:
        category = unquote(category)
    return cust_id, doc_type_name, category


def category_to_slug(category: str) -> str:
    """Convert a category name to a lowercase slug directory name."""
    slug = category.lower()
    slug = re.sub(r"[^a-z0-9]+", "-", slug)
    return slug.strip("-")


def sanitize_filename(name: str) -> str:
    """Turn a document title into a safe filename."""
    name = name.strip()
    name = re.sub(r'[<>:"/\\|?*]', "", name)
    name = re.sub(r"\s+", " ", name)
    if not name.lower().endswith(".pdf"):
        name += ".pdf"
    return name


def resolve_type_id(session: requests.Session, cust_id: str, category: str) -> int:
    """Look up the numeric type ID that contains the given category."""
    url = f"{BASE_URL}/api/{cust_id}/pub-doc/category/all?includeDocumentCount=false"
    resp = session.get(url, timeout=30)
    resp.raise_for_status()
    categories = resp.json()
    for c in categories:
        if c["title"].lower() == category.lower():
            return c["typeId"]
    sys.exit(f"Error: could not find category '{category}' in the API.")


def resolve_type_id_by_name(
    session: requests.Session, cust_id: str, type_name: str
) -> int:
    """Look up the numeric type ID by the document type title (e.g. 'Resolutions').

    Normalises underscores/dots in the URL segment to match API titles like
    'Misc. Documents'.
    """
    # Normalise URL-style name:  "Misc._Documents" → "Misc. Documents"
    normalised = type_name.replace("_", " ")
    url = f"{BASE_URL}/api/{cust_id}/pub-doc/category/all?includeDocumentCount=false"
    resp = session.get(url, timeout=30)
    resp.raise_for_status()
    categories = resp.json()
    seen_types: dict[int, str] = {}
    for c in categories:
        tid = c["typeId"]
        if tid not in seen_types:
            # Fetch the type info to get the actual title
            t_resp = session.get(
                f"{BASE_URL}/api/{cust_id}/pub-doc/type/{tid}?includeDocumentCount=false",
                timeout=30,
            )
            t_resp.raise_for_status()
            t_data = t_resp.json()
            t_title = t_data.get("type", {}).get("title", "")
            seen_types[tid] = t_title
            if t_title.lower() == normalised.lower():
                return tid
    sys.exit(
        f"Error: could not find type '{type_name}' in API.\n"
        f"Available types: {list(seen_types.values())}"
    )


def fetch_all_documents(
    session: requests.Session, cust_id: str, type_id: int
) -> list[dict]:
    """Return all PDF documents for a type (no category filter)."""
    api_url = (
        f"{BASE_URL}/api/{cust_id}/pub-doc/type/{type_id}"
        f"?includeDocumentCount=false"
    )
    resp = session.get(api_url, timeout=60)
    resp.raise_for_status()
    data = resp.json()
    docs = data.get("documents", data) if isinstance(data, dict) else data
    return [d for d in docs if d.get("extension", "").lower() == "pdf"]


def fetch_document_list(
    session: requests.Session, cust_id: str, type_id: int, category: str
) -> list[dict]:
    """Return the list of documents for a category from the JSON API."""
    from urllib.parse import quote

    api_url = (
        f"{BASE_URL}/api/{cust_id}/pub-doc/type/{type_id}"
        f"?includeDocumentCount=false&filterCategory={quote(category)}"
    )
    resp = session.get(api_url, timeout=60)
    resp.raise_for_status()
    data = resp.json()
    docs = data.get("documents", data) if isinstance(data, dict) else data
    return [
        d
        for d in docs
        if d.get("category", {}).get("title") == category
        and d.get("extension", "").lower() == "pdf"
    ]


def download_pdf(session: requests.Session, url: str, filepath: str) -> bool:
    """Download a single PDF. Returns True on success."""
    try:
        resp = session.get(url, timeout=60, stream=True)
        resp.raise_for_status()
        with open(filepath, "wb") as f:
            for chunk in resp.iter_content(chunk_size=8192):
                f.write(chunk)
        return True
    except requests.RequestException as e:
        print(f"  ERROR downloading {url}: {e}")
        return False


def load_manifest(path: str) -> dict[str, str]:
    """Load the manifest of already-downloaded doc IDs -> filenames."""
    if os.path.exists(path):
        with open(path) as f:
            return json.load(f)
    return {}


def save_manifest(manifest: dict[str, str], path: str) -> None:
    """Persist the manifest to disk."""
    with open(path, "w") as f:
        json.dump(manifest, f, indent=2)


def _download_batch(
    session: requests.Session,
    cust_id: str,
    docs: list[dict],
    manifest: dict[str, str],
    manifest_path: str,
    output_dir: str,
    filename_prefix: str = "",
) -> int:
    """Download a list of docs, update manifest. Returns count of successes."""
    to_download = [d for d in docs if str(d["id"]) not in manifest]
    print(
        f"  {len(docs) - len(to_download)} already downloaded, {len(to_download)} new."
    )
    if not to_download:
        return 0

    success = 0
    for i, doc in enumerate(to_download, 1):
        doc_id = doc["id"]
        title = doc.get("title", str(doc_id))
        raw_name = f"{filename_prefix}{title}" if filename_prefix else title
        filename = sanitize_filename(raw_name)
        filepath = os.path.join(output_dir, filename)

        # Handle duplicate filenames
        if os.path.exists(filepath):
            base, fext = os.path.splitext(filepath)
            n = 2
            while os.path.exists(f"{base} ({n}){fext}"):
                n += 1
            filepath = f"{base} ({n}){fext}"

        url = f"{BASE_URL}/api/{cust_id}/pub-doc/{doc_id}/download"
        print(f"  [{i}/{len(to_download)}] {filename}")
        if download_pdf(session, url, filepath):
            success += 1
            manifest[str(doc_id)] = os.path.basename(filepath)
            save_manifest(manifest, manifest_path)

        time.sleep(0.5)
    return success


def main() -> None:
    """Parse the ecode360 URL from argv and download its PDFs.

    Category URLs (?category=...) download that one category into a slug
    directory; section URLs (no category) download every document for the type,
    grouped by section heading with a per-section filename prefix.
    """
    if len(sys.argv) != 2:
        sys.exit(
            "Usage: python download_bot_minutes.py URL\n"
            "Example: python download_bot_minutes.py "
            "'https://ecode360.com/CR0035/documents/Minutes?category=Planning%20Board'\n"
            "         python download_bot_minutes.py "
            "'https://ecode360.com/CR0035/documents/Resolutions'"
        )

    page_url = sys.argv[1]
    cust_id, doc_type_name, category = parse_page_url(page_url)

    session = requests.Session()
    session.headers.update(
        {
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0.0.0 Safari/537.36",
        }
    )

    if category:
        # ── Category-based download (original flow) ──
        slug = category_to_slug(category)
        output_dir = os.path.join(SCRIPT_DIR, slug)
        manifest_path = os.path.join(output_dir, ".manifest.json")
        os.makedirs(output_dir, exist_ok=True)

        print(f"Category: {category}")
        print(f"Output:   {output_dir}/")
        print("Resolving type ID...")

        type_id = resolve_type_id(session, cust_id, category)
        print(f"  Type ID: {type_id}")

        print("Fetching document list from API...")
        docs = fetch_document_list(session, cust_id, type_id, category)
        print(f"  Found {len(docs)} {category} PDF(s).")

        if not docs:
            print("No documents found!")
            return

        manifest = load_manifest(manifest_path)
        downloaded = _download_batch(
            session, cust_id, docs, manifest, manifest_path, output_dir
        )
        print(f"\nDone. Downloaded {downloaded} new file(s).")
    else:
        # ── Section-based download (Resolutions, Misc._Documents, etc.) ──
        slug = category_to_slug(doc_type_name)
        output_dir = os.path.join(SCRIPT_DIR, slug)
        manifest_path = os.path.join(output_dir, ".manifest.json")
        os.makedirs(output_dir, exist_ok=True)

        print(f"Type:   {doc_type_name}")
        print(f"Output: {output_dir}/")
        print("Resolving type ID...")

        type_id = resolve_type_id_by_name(session, cust_id, doc_type_name)
        print(f"  Type ID: {type_id}")

        print("Fetching all documents from API...")
        docs = fetch_all_documents(session, cust_id, type_id)
        print(f"  Found {len(docs)} PDF(s) total.")

        if not docs:
            print("No documents found!")
            return

        # Group by category (= section heading)
        sections: dict[str, list[dict]] = {}
        for d in docs:
            sec = d.get("category", {}).get("title", "(Uncategorized)")
            sections.setdefault(sec, []).append(d)

        manifest = load_manifest(manifest_path)
        total_downloaded = 0

        for section_name, section_docs in sorted(sections.items()):
            prefix = f"{section_name} - "
            print(f"\n[Section: {section_name}]  ({len(section_docs)} docs)")
            total_downloaded += _download_batch(
                session,
                cust_id,
                section_docs,
                manifest,
                manifest_path,
                output_dir,
                filename_prefix=prefix,
            )

        print(f"\nDone. Downloaded {total_downloaded} new file(s).")


if __name__ == "__main__":
    main()
