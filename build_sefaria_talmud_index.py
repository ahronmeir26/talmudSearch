#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import sqlite3
import ssl
import time
import unicodedata
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

BASE_URL = "https://www.sefaria.org"
INDEX_URL = f"{BASE_URL}/api/index/"
TEXT_URL_TEMPLATE = (
    BASE_URL
    + "/api/texts/{ref}?context=0&commentary=0&pad=0&vhe=Wikisource_Talmud_Bavli"
)
USER_AGENT = "talmud-search-indexer/3.0"

TAG_RE = re.compile(r"<[^>]+>")
HEBREW_WORD_RE = re.compile(r"[א-ת]+(?:['׳][א-ת]+)?")

try:
    import certifi  # type: ignore
except ImportError:  # pragma: no cover
    certifi = None


def build_ssl_context(verify: bool = True) -> ssl.SSLContext:
    if not verify:
        return ssl._create_unverified_context()
    if certifi is not None:
        return ssl.create_default_context(cafile=certifi.where())
    return ssl.create_default_context()


def fetch_json(url: str, *, retries: int = 3, delay_seconds: float = 1.0) -> Any:
    request = Request(url, headers={"User-Agent": USER_AGENT})
    last_error: Exception | None = None
    verified_context = build_ssl_context(verify=True)
    unverified_context = build_ssl_context(verify=False)
    for attempt in range(1, retries + 1):
        try:
            with urlopen(request, timeout=60, context=verified_context) as response:
                return json.load(response)
        except ssl.SSLCertVerificationError as error:
            last_error = error
            try:
                with urlopen(request, timeout=60, context=unverified_context) as response:
                    return json.load(response)
            except (HTTPError, URLError, TimeoutError, json.JSONDecodeError) as retry_error:
                last_error = retry_error
        except URLError as error:
            reason = getattr(error, "reason", None)
            last_error = error
            if not isinstance(reason, ssl.SSLCertVerificationError):
                if attempt == retries:
                    break
                time.sleep(delay_seconds * attempt)
                continue
            try:
                with urlopen(request, timeout=60, context=unverified_context) as response:
                    return json.load(response)
            except (HTTPError, URLError, TimeoutError, json.JSONDecodeError) as retry_error:
                last_error = retry_error
        except (HTTPError, TimeoutError, json.JSONDecodeError) as error:
            last_error = error
            if attempt == retries:
                break
            time.sleep(delay_seconds * attempt)
    raise RuntimeError(f"Failed to fetch {url}: {last_error}") from last_error


def discover_bavli_tractates() -> list[str]:
    payload = fetch_json(INDEX_URL)
    talmud_node = next(node for node in payload if node.get("category") == "Talmud")
    bavli_node = next(
        node for node in talmud_node.get("contents", []) if node.get("category") == "Bavli"
    )
    sedarim = bavli_node.get("contents", [])[:6]
    tractates: list[str] = []
    for seder in sedarim:
        for tractate in seder.get("contents", []):
            title = tractate.get("title")
            categories = tractate.get("categories") or []
            if title and categories[:2] == ["Talmud", "Bavli"]:
                tractates.append(title)
    return tractates


def get_tractate_max_section(tractate: str) -> int:
    url = f"{INDEX_URL}{quote(tractate)}?with_content_counts=1"
    payload = fetch_json(url)
    lengths = payload.get("schema", {}).get("lengths") or []
    if not lengths:
        raise RuntimeError(f"Missing tractate length for {tractate}")
    return int(lengths[0])


def amud_ref(section_number: int) -> str:
    daf = (section_number // 2) + 1
    amud = "a" if section_number % 2 == 0 else "b"
    return f"{daf}{amud}"


def clean_text(text: str) -> str:
    no_tags = TAG_RE.sub(" ", text)
    unescaped = html.unescape(no_tags)
    normalized = unicodedata.normalize("NFKD", unescaped)
    without_marks = "".join(
        char for char in normalized if unicodedata.category(char) != "Mn"
    )
    return unicodedata.normalize("NFC", without_marks)


def iter_words(line_text: str) -> list[str]:
    return HEBREW_WORD_RE.findall(clean_text(line_text))


def hash_word(word: str) -> str:
    return hashlib.sha256(word.encode("utf-8")).hexdigest()


def encode_varint(value: int) -> bytes:
    if value < 0:
        raise ValueError("varint value must be non-negative")
    output = bytearray()
    while value >= 0x80:
        output.append((value & 0x7F) | 0x80)
        value >>= 7
    output.append(value)
    return bytes(output)


def append_varint(buffer: bytearray, value: int) -> None:
    buffer.extend(encode_varint(value))


def decode_varints(data: bytes) -> list[int]:
    values: list[int] = []
    value = 0
    shift = 0
    for byte in data:
        value |= (byte & 0x7F) << shift
        if byte & 0x80:
            shift += 7
            continue
        values.append(value)
        value = 0
        shift = 0
    if shift != 0:
        raise ValueError("truncated varint stream")
    return values


def init_db(db_path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(db_path)
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("PRAGMA synchronous=NORMAL")
    connection.execute("PRAGMA temp_store=MEMORY")
    connection.execute("PRAGMA page_size=4096")
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS tractates (
            tractate TEXT PRIMARY KEY,
            total_amudim INTEGER NOT NULL,
            downloaded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS pages (
            page_id INTEGER PRIMARY KEY,
            tractate TEXT NOT NULL,
            amud_index INTEGER NOT NULL,
            page TEXT NOT NULL,
            ref TEXT NOT NULL,
            line_count INTEGER NOT NULL,
            UNIQUE (tractate, amud_index),
            UNIQUE (tractate, page)
        );

        CREATE TABLE IF NOT EXISTS vocabulary (
            word_id INTEGER PRIMARY KEY,
            word TEXT NOT NULL UNIQUE,
            word_hash TEXT NOT NULL,
            occurrences_count INTEGER NOT NULL,
            postings_blob BLOB NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_vocabulary_word ON vocabulary (word);
        CREATE INDEX IF NOT EXISTS idx_vocabulary_hash ON vocabulary (word_hash);
        """
    )
    return connection


def reset_compressed_index(connection: sqlite3.Connection) -> None:
    connection.executescript(
        """
        DROP INDEX IF EXISTS idx_vocabulary_hash;
        DROP INDEX IF EXISTS idx_vocabulary_word;
        DROP TABLE IF EXISTS vocabulary;
        DROP TABLE IF EXISTS pages;
        DROP TABLE IF EXISTS tractates;

        CREATE TABLE tractates (
            tractate TEXT PRIMARY KEY,
            total_amudim INTEGER NOT NULL,
            downloaded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE pages (
            page_id INTEGER PRIMARY KEY,
            tractate TEXT NOT NULL,
            amud_index INTEGER NOT NULL,
            page TEXT NOT NULL,
            ref TEXT NOT NULL,
            line_count INTEGER NOT NULL,
            UNIQUE (tractate, amud_index),
            UNIQUE (tractate, page)
        );

        CREATE TABLE vocabulary (
            word_id INTEGER PRIMARY KEY,
            word TEXT NOT NULL UNIQUE,
            word_hash TEXT NOT NULL,
            occurrences_count INTEGER NOT NULL,
            postings_blob BLOB NOT NULL
        );

        CREATE INDEX idx_vocabulary_word ON vocabulary (word);
        CREATE INDEX idx_vocabulary_hash ON vocabulary (word_hash);
        """
    )
    connection.commit()


def insert_page(
    connection: sqlite3.Connection,
    tractate: str,
    amud_index: int,
    page: str,
    page_ref: str,
    lines: list[str],
) -> int:
    cursor = connection.execute(
        """
        INSERT INTO pages (tractate, amud_index, page, ref, line_count)
        VALUES (?, ?, ?, ?, ?)
        """,
        (tractate, amud_index, page, page_ref, len(lines)),
    )
    return int(cursor.lastrowid)


def add_occurrence(
    postings_buffers: dict[str, bytearray],
    word_stats: dict[str, tuple[int, int, int, int]],
    word: str,
    page_id: int,
    line_number: int,
    page_word_position: int,
) -> None:
    buffer = postings_buffers.setdefault(word, bytearray())
    last_page_id, last_line_number, last_page_word_position, count = word_stats.get(
        word, (0, 0, 0, 0)
    )
    page_delta = page_id - last_page_id
    if page_delta < 0:
        raise ValueError("page ids must be monotonic")
    append_varint(buffer, page_delta)
    if page_delta == 0:
        append_varint(buffer, line_number - last_line_number)
        append_varint(buffer, page_word_position - last_page_word_position)
    else:
        append_varint(buffer, line_number)
        append_varint(buffer, page_word_position)
    word_stats[word] = (page_id, line_number, page_word_position, count + 1)


def persist_vocabulary(
    connection: sqlite3.Connection,
    postings_buffers: dict[str, bytearray],
    word_stats: dict[str, tuple[int, int, int, int]],
) -> None:
    rows = []
    for word in sorted(postings_buffers):
        count = word_stats[word][3]
        rows.append(
            (
                word,
                hash_word(word),
                count,
                sqlite3.Binary(bytes(postings_buffers[word])),
            )
        )
    connection.executemany(
        """
        INSERT INTO vocabulary (word, word_hash, occurrences_count, postings_blob)
        VALUES (?, ?, ?, ?)
        """,
        rows,
    )
    connection.commit()


def build_index_from_raw(output_dir: Path) -> None:
    raw_dir = output_dir / "raw"
    db_path = output_dir / "talmud_word_index.sqlite"
    if not raw_dir.exists():
        raise RuntimeError(f"Missing raw directory at {raw_dir}")
    if db_path.exists():
        db_path.unlink()

    connection = init_db(db_path)
    reset_compressed_index(connection)

    postings_buffers: dict[str, bytearray] = {}
    word_stats: dict[str, tuple[int, int, int, int]] = {}
    page_counter = 0

    tractates = discover_bavli_tractates()
    total_pages = 0
    for tractate in tractates:
        max_section = get_tractate_max_section(tractate)
        total_pages += max_section - 1

    for tractate in tractates:
        tractate_dir = raw_dir / tractate.replace(" ", "_")
        max_section = get_tractate_max_section(tractate)
        total_amudim = max_section - 1

        for section_number in range(2, max_section + 1):
            amud_index = section_number - 1
            page = amud_ref(section_number)
            raw_path = tractate_dir / f"{page}.json"
            if not raw_path.exists():
                raise RuntimeError(f"Missing raw page payload: {raw_path}")
            payload = json.loads(raw_path.read_text(encoding="utf-8"))
            lines = payload.get("he") or []
            page_ref = payload.get("ref", f"{tractate} {page}")
            page_id = insert_page(connection, tractate, amud_index, page, page_ref, lines)

            page_word_position = 0
            for line_number, line_text in enumerate(lines, start=1):
                for word in iter_words(line_text):
                    page_word_position += 1
                    add_occurrence(
                        postings_buffers,
                        word_stats,
                        word,
                        page_id,
                        line_number,
                        page_word_position,
                    )

            page_counter += 1
            if page_counter % 200 == 0 or page_counter == total_pages:
                connection.commit()
                print(f"Indexed {page_counter}/{total_pages} pages")

        connection.execute(
            """
            INSERT OR REPLACE INTO tractates (tractate, total_amudim)
            VALUES (?, ?)
            """,
            (tractate, total_amudim),
        )
        connection.commit()

    persist_vocabulary(connection, postings_buffers, word_stats)
    write_summary(connection, output_dir / "summary.json")
    connection.execute("VACUUM")
    connection.close()


def download_and_index(
    output_dir: Path, *, overwrite: bool = False, pause_seconds: float = 0.0
) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    raw_dir = output_dir / "raw"
    raw_dir.mkdir(exist_ok=True)

    tractates = discover_bavli_tractates()
    print(f"Discovered {len(tractates)} Bavli tractates")
    for tractate in tractates:
        max_section = get_tractate_max_section(tractate)
        total_amudim = max_section - 1
        safe_name = tractate.replace(" ", "_")
        tractate_dir = raw_dir / safe_name
        tractate_dir.mkdir(exist_ok=True)
        print(f"Downloading {tractate} ({total_amudim} amudim)")

        for section_number in range(2, max_section + 1):
            page = amud_ref(section_number)
            ref = f"{tractate}.{page}"
            encoded_ref = quote(ref, safe="")
            url = TEXT_URL_TEMPLATE.format(ref=encoded_ref)
            payload = fetch_json(url)
            raw_path = tractate_dir / f"{page}.json"
            raw_path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            print(f"  {tractate} {page}")
            if pause_seconds:
                time.sleep(pause_seconds)

    build_index_from_raw(output_dir)


def write_summary(connection: sqlite3.Connection, path: Path) -> None:
    tractate_count = connection.execute("SELECT COUNT(*) FROM tractates").fetchone()[0]
    page_count = connection.execute("SELECT COUNT(*) FROM pages").fetchone()[0]
    line_count = connection.execute("SELECT COALESCE(SUM(line_count), 0) FROM pages").fetchone()[0]
    word_count = connection.execute(
        "SELECT COALESCE(SUM(occurrences_count), 0) FROM vocabulary"
    ).fetchone()[0]
    unique_word_count = connection.execute("SELECT COUNT(*) FROM vocabulary").fetchone()[0]
    summary = {
        "tractates": tractate_count,
        "pages": page_count,
        "lines": line_count,
        "word_occurrences": word_count,
        "unique_words": unique_word_count,
    }
    path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Download Bavli from Sefaria and build a compressed word index."
    )
    parser.add_argument(
        "--output-dir",
        default="data",
        help="Directory for raw API payloads, SQLite index, and summary output.",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Replace existing database contents before indexing.",
    )
    parser.add_argument(
        "--pause-seconds",
        type=float,
        default=0.0,
        help="Optional delay between API requests.",
    )
    parser.add_argument(
        "--rebuild-from-raw",
        action="store_true",
        help="Rebuild the compressed word index from existing raw JSON without downloading again.",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    output_dir = Path(args.output_dir)
    if args.rebuild_from_raw:
        build_index_from_raw(output_dir)
        return
    download_and_index(
        output_dir,
        overwrite=args.overwrite,
        pause_seconds=args.pause_seconds,
    )


if __name__ == "__main__":
    main()
