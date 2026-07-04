#!/usr/bin/env python3
"""Merge PDFs from category directories into compiled volumes.

Usage:
    python merge_pdfs.py [directory] [year|decade|all] [--max-size MB]

If no directory is given, all category directories are processed.

Modes:
    all     – merge every PDF into a single file (default); files without a
              parseable year are still included
    year    – one compiled PDF per calendar year
    decade  – one compiled PDF per decade (1990s, 2000s, …)

Options:
    --max-size MB  Maximum file size in megabytes before splitting (default: 100)

Examples:
    python merge_pdfs.py                              # all dirs, merge all
    python merge_pdfs.py planning-board                # one dir, merge all
    python merge_pdfs.py board-of-trustees year        # one dir, by year
    python merge_pdfs.py decade                        # all dirs, by decade
    python merge_pdfs.py --max-size 200                # all dirs, 200MB limit
"""

import os
import re
import sys
from collections import defaultdict

from pypdf import PdfReader, PdfWriter

DEFAULT_MAX_SIZE_MB = 100


def _split_if_oversized(pdf_path: str, max_bytes: int = DEFAULT_MAX_SIZE_MB * 1024 * 1024) -> None:
    """If *pdf_path* exceeds *max_bytes*, split it into numbered parts.

    Each part is written to the same directory with a " Part N" suffix.
    The original oversized file is removed after splitting.
    Uses incremental writing to ensure each part stays under the limit.
    """
    size = os.path.getsize(pdf_path)
    if size <= max_bytes:
        return

    reader = PdfReader(pdf_path)
    total_pages = len(reader.pages)
    avg_page_bytes = size / total_pages

    directory = os.path.dirname(pdf_path)
    stem = os.path.splitext(os.path.basename(pdf_path))[0]

    parts: list[tuple[str, int, int]] = []  # (path, start_page, end_page)
    part_num = 0
    page_idx = 0

    while page_idx < total_pages:
        part_num += 1
        part_name = f"{stem} Part {part_num}.pdf"
        part_path = os.path.join(directory, part_name)

        # Estimate how many pages fit, then write and verify
        est_pages = max(1, int(max_bytes / avg_page_bytes * 0.9))
        end = min(page_idx + est_pages, total_pages)

        writer = PdfWriter()
        for i in range(page_idx, end):
            writer.add_page(reader.pages[i])
        with open(part_path, "wb") as f:
            writer.write(f)

        # If still over limit and we have more than 1 page, shrink
        while os.path.getsize(part_path) > max_bytes and (end - page_idx) > 1:
            end -= max(1, (end - page_idx) // 4)
            writer = PdfWriter()
            for i in range(page_idx, end):
                writer.add_page(reader.pages[i])
            with open(part_path, "wb") as f:
                writer.write(f)

        part_size = os.path.getsize(part_path)
        print(
            f"  → {part_name} ({part_size // (1024 * 1024)}MB, "
            f"pages {page_idx + 1}–{end})"
        )
        parts.append((part_path, page_idx, end))
        page_idx = end

    os.remove(pdf_path)
    print(f"  Split into {part_num} parts (original removed)")


def extract_year(filename: str) -> int | None:
    """Extract a calendar year from a PDF filename.

    Looks for date patterns like MM.DD.YY, MM-DD-YYYY, MM_DD_YY,
    or a standalone 4-digit year.  Returns a 4-digit year int or None.
    """
    stem = os.path.splitext(filename)[0]

    # Pattern 1: MM.DD.YY(YY) or MM-DD-YY(YY) or MM_DD_YY(YY)
    m = re.search(r"\d{1,2}[\.\-_]\d{1,2}[\.\-_](\d{2,4})", stem)
    if m:
        return _normalize_year(m.group(1))

    # Pattern 2: MMDDYY (6 consecutive digits, last 2 are year)
    m = re.search(r"(?<!\d)(\d{6})(?!\d)", stem)
    if m:
        return _normalize_year(m.group(1)[4:])

    # Pattern 3: standalone 4-digit year like "2019" or "- 2017 -"
    m = re.search(r"(?<!\d)((?:19|20)\d{2})(?!\d)", stem)
    if m:
        return int(m.group(1))

    return None


def _normalize_year(y: str) -> int:
    """Convert a 2- or 4-digit year string to a 4-digit int."""
    n = int(y)
    if n >= 100:
        return n
    return 2000 + n if n < 90 else 1900 + n


def parse_date_for_sort(filename: str) -> tuple[int, int, int]:
    """Extract (year, month, day) for chronological sorting.

    Returns (0, 0, 0) if no date is found so undated files sort first.
    """
    stem = os.path.splitext(filename)[0]

    m = re.search(r"(\d{1,2})[\.\-_](\d{1,2})[\.\-_](\d{2,4})", stem)
    if m:
        month, day = int(m.group(1)), int(m.group(2))
        year = _normalize_year(m.group(3))
        return (year, month, day)

    m = re.search(r"(?<!\d)(\d{6})(?!\d)", stem)
    if m:
        digits = m.group(1)
        month, day = int(digits[:2]), int(digits[2:4])
        year = _normalize_year(digits[4:])
        return (year, month, day)

    return (0, 0, 0)


def _year_to_decade_label(year: int) -> str:
    """Return a decade label like '1990s', '2000s', etc."""
    base = (year // 10) * 10
    return f"{base}s"


def _group_pdfs(src_dir: str, mode: str) -> tuple[dict[str, list[str]], list[str]]:
    """Scan *src_dir* and group PDFs into buckets.

    Returns (groups, skipped) where groups maps a bucket key (year, decade
    label, or literal "all") to its list of filenames.
    """
    groups: dict[str, list[str]] = defaultdict(list)
    skipped: list[str] = []

    for fname in os.listdir(src_dir):
        if not fname.lower().endswith(".pdf"):
            continue
        year = extract_year(fname)
        if mode == "year":
            if year is None:
                skipped.append(fname)
                continue
            groups[str(year)].append(fname)
        elif mode == "decade":
            if year is None:
                skipped.append(fname)
                continue
            groups[_year_to_decade_label(year)].append(fname)
        else:  # all — include every PDF, even without a parseable year
            groups["all"].append(fname)

    return groups, skipped


MODES = ("year", "decade", "all")


def _find_category_dirs(base: str = ".") -> list[str]:
    """Return subdirectories of *base* that contain at least one PDF."""
    dirs = []
    for entry in sorted(os.listdir(base)):
        path = os.path.join(base, entry)
        if not os.path.isdir(path) or entry.startswith("."):
            continue
        if any(f.lower().endswith(".pdf") for f in os.listdir(path)):
            dirs.append(path)
    return dirs


def _merge_directory(
    src_dir: str, mode: str, max_bytes: int = DEFAULT_MAX_SIZE_MB * 1024 * 1024
) -> None:
    """Merge PDFs in *src_dir* according to *mode*."""
    out_dir = os.path.join(src_dir, "compiled")
    os.makedirs(out_dir, exist_ok=True)

    groups, skipped = _group_pdfs(src_dir, mode)

    if skipped:
        print(f"Warning: could not determine year for {len(skipped)} file(s):")
        for s in sorted(skipped):
            print(f"  {s}")
        print()

    if not groups:
        print("No PDF files with recognizable dates found.")
        return

    total_files = sum(len(v) for v in groups.values())

    # Derive a common prefix for output filenames (e.g. "BOT Minutes").
    all_files = [f for files in groups.values() for f in files]
    prefix = _common_prefix(all_files)

    if mode == "all":
        print(f"Merging {total_files} file(s) into a single PDF\n")
    elif mode == "decade":
        print(
            f"Found {total_files} files across {len(groups)} decade(s) "
            f"({min(groups)}–{max(groups)})\n"
        )
    else:
        years = sorted(groups)
        print(
            f"Found PDFs spanning {years[0]}–{years[-1]} "
            f"({total_files} files, {len(groups)} years)\n"
        )

    for key in sorted(groups):
        files = groups[key]
        files.sort(key=parse_date_for_sort)

        if mode == "all":
            out_name = f"{prefix}Complete.pdf" if prefix else "Complete.pdf"
        else:
            out_name = f"{prefix}{key}.pdf" if prefix else f"{key}.pdf"
        out_path = os.path.join(out_dir, out_name)

        print(f"[{key}] Merging {len(files)} file(s) → {out_name}")

        writer = PdfWriter()
        for fname in files:
            fpath = os.path.join(src_dir, fname)
            try:
                reader = PdfReader(fpath)
                for page in reader.pages:
                    writer.add_page(page)
            except Exception as e:
                print(f"  Warning: skipping {fname} ({e})")

        with open(out_path, "wb") as f:
            writer.write(f)

        _split_if_oversized(out_path, max_bytes=max_bytes)

    print(f"\nDone. Compiled PDFs written to {out_dir}/")


def main() -> None:
    """Parse CLI arguments and merge the selected directories.

    Reads an optional ``--max-size MB`` flag, an optional target directory, and
    an optional mode (``year``/``decade``/``all``) from argv. With no directory,
    every category directory under the CWD that contains PDFs is processed.
    """
    args = sys.argv[1:]

    # Parse --max-size flag
    max_size_mb = DEFAULT_MAX_SIZE_MB
    if "--max-size" in args:
        idx = args.index("--max-size")
        if idx + 1 >= len(args):
            sys.exit("Error: --max-size requires a value in MB.")
        try:
            max_size_mb = int(args[idx + 1])
        except ValueError:
            sys.exit(
                f"Error: --max-size value must be an integer, got '{args[idx + 1]}'."
            )
        args = args[:idx] + args[idx + 2 :]

    max_bytes = max_size_mb * 1024 * 1024

    # Parse remaining arguments: [directory] [mode]
    src_dir = None
    mode = "all"

    for arg in args:
        if arg.lower() in MODES:
            mode = arg.lower()
        elif src_dir is None:
            src_dir = arg
        else:
            sys.exit(
                "Usage: python merge_pdfs.py [directory] [year|decade|all] [--max-size MB]"
            )

    if src_dir:
        if not os.path.isdir(src_dir):
            sys.exit(f"Error: '{src_dir}' is not a directory.")
        dirs = [src_dir]
    else:
        dirs = _find_category_dirs()
        if not dirs:
            sys.exit("No category directories with PDFs found.")
        print(
            f"Processing {len(dirs)} categor{'y' if len(dirs) == 1 else 'ies'}: "
            f"{', '.join(os.path.basename(d) for d in dirs)}\n"
        )

    for d in dirs:
        print(f"{'=' * 60}")
        print(f"  {os.path.basename(d)}")
        print(f"{'=' * 60}")
        _merge_directory(d, mode, max_bytes=max_bytes)


def _common_prefix(filenames: list[str]) -> str:
    """Find a useful common prefix from filenames for the output name.

    E.g. ["PB Minutes 03.12.19.pdf", "PB Minutes 02.26.19.pdf"] → "PB Minutes "
    """
    if not filenames:
        return ""
    # Strip date-like suffixes to find the label part
    labels: list[str] = []
    for f in filenames:
        stem = os.path.splitext(f)[0]
        # Remove everything from the first digit onward
        m = re.match(r"^(.*?)\s*\d", stem)
        if m:
            labels.append(m.group(1).strip())
    if not labels:
        return ""
    # Pick the most common label
    from collections import Counter

    most_common = Counter(labels).most_common(1)[0][0]
    return most_common + " " if most_common else ""


if __name__ == "__main__":
    main()
