"""Local WebP thumbnail caching (400px, SHA-256 content-addressed) & 64-bit pHash pipeline."""

from __future__ import annotations

import hashlib
import io
import time
from pathlib import Path
from typing import Callable

import imagehash
from PIL import Image

from byzcoins.config import ProjectPaths
from byzcoins.connectors import fetch_url, make_http_client
from byzcoins.db import open_db

THUMB_MAX_PX = 400
WEBP_QUALITY = 75


def process_image_bytes(
    image_bytes: bytes,
    *,
    images_root: Path,
    max_px: int = THUMB_MAX_PX,
    quality: int = WEBP_QUALITY,
) -> dict[str, object]:
    """Convert raw image bytes into a SHA-256 content-addressed WebP thumbnail and compute pHash."""
    sha256 = hashlib.sha256(image_bytes).hexdigest()
    with Image.open(io.BytesIO(image_bytes)) as img:
        rgb = img.convert("RGB")
        phash_hex = str(imagehash.phash(rgb))
        thumb = rgb.copy()
        thumb.thumbnail((max_px, max_px), Image.Resampling.LANCZOS)
        w, h = thumb.size

        subdir = images_root / sha256[:2]
        subdir.mkdir(parents=True, exist_ok=True)
        out_path = subdir / f"{sha256}.webp"
        if not out_path.exists():
            thumb.save(out_path, format="WEBP", quality=quality, method=6)

    return {
        "image_sha256": sha256,
        "phash": phash_hex,
        "local_thumb_path": str(out_path),
        "width_px": w,
        "height_px": h,
    }


def phash_distance(hash_a: str | None, hash_b: str | None) -> int | None:
    """Compute Hamming distance between two 64-bit hex pHash strings."""
    if not hash_a or not hash_b:
        return None
    try:
        return int(imagehash.hex_to_hash(hash_a) - imagehash.hex_to_hash(hash_b))
    except Exception:
        return None


def fetch_missing_images(
    paths: ProjectPaths,
    *,
    source_id: str | None = None,
    limit: int = 50,
    delay_s: float = 0.2,
    on_progress: Callable[[int, int, str], None] | None = None,
) -> dict[str, int]:
    """Download remote coin_images without local WebP thumbnails, compute SHA-256 & pHash."""
    images_root = paths.storage_dir / "images"
    stats = {"processed": 0, "cached": 0, "errors": 0}

    with open_db(paths.coins_db) as conn:
        sql = """
            SELECT i.image_id, i.coin_id, i.side, i.image_url, c.source_id
            FROM coin_images i
            JOIN coin_records c ON c.coin_id = i.coin_id
            WHERE i.image_url IS NOT NULL
              AND (i.local_thumb_path IS NULL OR i.phash IS NULL)
        """
        params: list[object] = []
        if source_id:
            sql += " AND c.source_id = ?"
            params.append(source_id)
        sql += " ORDER BY i.image_id ASC LIMIT ?"
        params.append(limit)
        rows = conn.execute(sql, params).fetchall()

        if not rows:
            return stats

        with make_http_client(timeout_s=20.0) as client:
            for idx, row in enumerate(rows, start=1):
                try:
                    resp = fetch_url(client, str(row["image_url"]))
                    meta = process_image_bytes(resp.content, images_root=images_root)
                    conn.execute(
                        """
                        UPDATE coin_images
                        SET local_thumb_path = ?, image_sha256 = ?, phash = ?,
                            width_px = ?, height_px = ?
                        WHERE image_id = ?
                        """,
                        (
                            meta["local_thumb_path"],
                            meta["image_sha256"],
                            meta["phash"],
                            meta["width_px"],
                            meta["height_px"],
                            row["image_id"],
                        ),
                    )
                    stats["cached"] += 1
                    if on_progress:
                        on_progress(idx, len(rows), f"cached img#{row['image_id']} ({meta['phash']})")
                except Exception:
                    stats["errors"] += 1
                stats["processed"] += 1
                if idx % 20 == 0:
                    conn.commit()
                if delay_s > 0:
                    time.sleep(delay_s)
        conn.commit()

    return stats
