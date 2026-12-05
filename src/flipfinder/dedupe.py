"""Cross-platform duplicate detection by photo.

Each listing's main photo gets a 64-bit difference hash (dHash). Two photos
whose hashes differ in 6 bits or fewer are treated as the same item, so the
same jacket posted on three platforms shows once in the feed (the cheapest
copy, with an "also on" count).
"""

from __future__ import annotations

import io
import sqlite3
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Callable

MAX_DISTANCE = 6


def dhash(image_bytes: bytes) -> str:
    from PIL import Image

    with Image.open(io.BytesIO(image_bytes)) as img:
        small = img.convert("L").resize((9, 8), Image.Resampling.LANCZOS)
        px = list(small.tobytes())
    bits = 0
    for row in range(8):
        for col in range(8):
            bits = (bits << 1) | (px[row * 9 + col] < px[row * 9 + col + 1])
    return f"{bits:016x}"


def hamming(a: str, b: str) -> int:
    return (int(a, 16) ^ int(b, 16)).bit_count()


def _fetch(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "FlipFinder/0.1"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return resp.read(5_000_000)


def hash_missing_images(
    conn: sqlite3.Connection, *, fetch: Callable[[str], bytes] = _fetch, limit: int = 300, workers: int = 8
) -> int:
    """Download and hash photos for active listings that have none yet. Returns how many were hashed."""
    rows = conn.execute(
        "SELECT id, image_url FROM listings WHERE status = 'active' AND image_url IS NOT NULL "
        "AND image_hash IS NULL LIMIT ?",
        (limit,),
    ).fetchall()

    def work(row: sqlite3.Row) -> tuple[int, str | None]:
        try:
            return row["id"], dhash(fetch(row["image_url"]))
        except Exception:
            return row["id"], None

    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(work, rows))
    done = [(h, lid) for lid, h in results if h]
    conn.executemany("UPDATE listings SET image_hash = ? WHERE id = ?", done)
    conn.commit()
    return len(done)


def assign_duplicate_groups(conn: sqlite3.Connection, *, max_distance: int = MAX_DISTANCE) -> int:
    """Group active listings with near-identical photos. Returns the number of multi-listing groups."""
    rows = conn.execute(
        "SELECT id, image_hash, brand_id FROM listings WHERE status = 'active' AND image_hash IS NOT NULL ORDER BY id"
    ).fetchall()
    parent = {r["id"]: r["id"] for r in rows}

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    # Compare within a brand (or across all unknown-brand listings): keeps it fast.
    by_brand: dict[int | None, list[sqlite3.Row]] = {}
    for r in rows:
        by_brand.setdefault(r["brand_id"], []).append(r)
    for group in by_brand.values():
        hashes = [(r["id"], int(r["image_hash"], 16)) for r in group]
        for i, (a_id, a) in enumerate(hashes):
            for b_id, b in hashes[i + 1:]:
                if (a ^ b).bit_count() <= max_distance:
                    parent[find(b_id)] = find(a_id)

    members: dict[int, list[int]] = {}
    for lid in parent:
        members.setdefault(find(lid), []).append(lid)
    conn.execute("UPDATE listings SET dup_group = NULL WHERE status = 'active'")
    updates = [(min(ids), lid) for ids in members.values() if len(ids) > 1 for lid in ids]
    conn.executemany("UPDATE listings SET dup_group = ? WHERE id = ?", updates)
    conn.commit()
    return sum(1 for ids in members.values() if len(ids) > 1)
