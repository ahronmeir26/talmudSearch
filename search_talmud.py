#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import sqlite3
from bisect import bisect_left
from pathlib import Path
from typing import Any

from build_sefaria_talmud_index import clean_text, decode_varints, iter_words


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Search the indexed Bavli by ordered multi-word proximity."
    )
    parser.add_argument("query", help="Hebrew query string to search for.")
    parser.add_argument(
        "--data-dir",
        default="data",
        help="Directory containing talmud_word_index.sqlite and raw/.",
    )
    parser.add_argument(
        "--max-gap",
        type=int,
        default=3,
        help="Maximum number of intervening words allowed between consecutive query words.",
    )
    parser.add_argument(
        "--max-line-gap",
        type=int,
        default=1,
        help="Maximum line distance allowed between consecutive query words.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=20,
        help="Maximum number of matches to print.",
    )
    return parser.parse_args()


def normalize_query(query: str) -> list[str]:
    return iter_words(query)


def decode_postings_blob(blob: bytes) -> list[tuple[int, int, int]]:
    values = decode_varints(blob)
    if len(values) % 3 != 0:
        raise ValueError("postings blob length is not divisible into triples")
    page_id = 0
    line_number = 0
    page_word_position = 0
    postings: list[tuple[int, int, int]] = []
    for index in range(0, len(values), 3):
        page_delta, line_value, pos_value = values[index : index + 3]
        page_id += page_delta
        if page_delta == 0:
            line_number += line_value
            page_word_position += pos_value
        else:
            line_number = line_value
            page_word_position = pos_value
        postings.append((page_id, page_word_position, line_number))
    return postings


def load_postings(
    connection: sqlite3.Connection, words: list[str]
) -> tuple[dict[str, dict[int, list[tuple[int, int, int]]]], dict[int, tuple[str, str]]]:
    word_postings: dict[str, dict[int, list[tuple[int, int, int]]]] = {}
    needed_page_ids: set[int] = set()

    for word in words:
        row = connection.execute(
            "SELECT postings_blob FROM vocabulary WHERE word = ?",
            (word,),
        ).fetchone()
        by_page: dict[int, list[tuple[int, int, int]]] = {}
        if row is not None:
            for page_id, page_word_position, line_number in decode_postings_blob(row[0]):
                by_page.setdefault(page_id, []).append(
                    (page_word_position, line_number, page_word_position)
                )
                needed_page_ids.add(page_id)
        word_postings[word] = by_page

    if not needed_page_ids:
        return word_postings, {}

    placeholders = ",".join("?" for _ in needed_page_ids)
    page_lookup = {
        int(page_id): (tractate, page)
        for page_id, tractate, page in connection.execute(
            f"SELECT page_id, tractate, page FROM pages WHERE page_id IN ({placeholders})",
            tuple(sorted(needed_page_ids)),
        )
    }
    return word_postings, page_lookup


def find_page_matches(
    positions_per_word: list[list[tuple[int, int, int]]],
    max_gap: int,
    max_line_gap: int,
) -> list[list[tuple[int, int, int]]]:
    if not positions_per_word:
        return []

    later_positions = [[entry[0] for entry in group] for group in positions_per_word[1:]]
    matches: list[list[tuple[int, int, int]]] = []

    for first in positions_per_word[0]:
        chain = [first]
        prev_pos, prev_line, _ = first
        valid = True
        for group, pos_only in zip(positions_per_word[1:], later_positions):
            lower_bound = prev_pos + 1
            index = bisect_left(pos_only, lower_bound)
            chosen: tuple[int, int, int] | None = None
            while index < len(group):
                candidate = group[index]
                candidate_pos, candidate_line, _ = candidate
                if candidate_pos - prev_pos - 1 > max_gap:
                    break
                if abs(candidate_line - prev_line) <= max_line_gap:
                    chosen = candidate
                    break
                index += 1
            if chosen is None:
                valid = False
                break
            chain.append(chosen)
            prev_pos, prev_line, _ = chosen
        if valid:
            matches.append(chain)
    return matches


def load_page_lines(data_dir: Path, tractate: str, page: str) -> list[str]:
    raw_path = data_dir / "raw" / tractate.replace(" ", "_") / f"{page}.json"
    payload = json.loads(raw_path.read_text(encoding="utf-8"))
    return [clean_text(line) for line in (payload.get("he") or [])]


def search_pages(
    connection: sqlite3.Connection,
    words: list[str],
    *,
    max_gap: int,
    max_line_gap: int,
) -> list[tuple[str, str, list[list[tuple[int, int, int]]]]]:
    postings, page_lookup = load_postings(connection, words)
    common_pages = set(postings[words[0]].keys())
    for word in words[1:]:
        common_pages &= set(postings[word].keys())

    results: list[tuple[str, str, list[list[tuple[int, int, int]]]]] = []
    for page_id in sorted(common_pages):
        tractate, page = page_lookup[page_id]
        positions_per_word = [postings[word][page_id] for word in words]
        matches = find_page_matches(positions_per_word, max_gap, max_line_gap)
        if matches:
            results.append((tractate, page, matches))
    return results


def format_result(
    data_dir: Path,
    tractate: str,
    page: str,
    match: list[tuple[int, int, int]],
) -> dict[str, Any]:
    lines = load_page_lines(data_dir, tractate, page)
    start_line = max(1, min(item[1] for item in match) - 1)
    end_line = min(len(lines), max(item[1] for item in match) + 1)
    excerpt = [
        {"line_number": line_number, "text": lines[line_number - 1]}
        for line_number in range(start_line, end_line + 1)
    ]
    return {
        "tractate": tractate,
        "page": page,
        "positions": [item[0] for item in match],
        "excerpt": excerpt,
    }


def run_search(
    data_dir: Path,
    query: str,
    *,
    max_gap: int,
    max_line_gap: int,
    limit: int,
) -> tuple[list[str], list[dict[str, Any]]]:
    words = normalize_query(query)
    if not words:
        return [], []

    connection = sqlite3.connect(data_dir / "talmud_word_index.sqlite")
    page_results = search_pages(
        connection,
        words,
        max_gap=max_gap,
        max_line_gap=max_line_gap,
    )
    formatted: list[dict[str, Any]] = []
    for tractate, page, matches in page_results:
        for match in matches:
            if len(formatted) >= limit:
                connection.close()
                return words, formatted
            formatted.append(format_result(data_dir, tractate, page, match))
    connection.close()
    return words, formatted


def main() -> None:
    args = parse_args()
    data_dir = Path(args.data_dir)
    words, results = run_search(
        data_dir,
        args.query,
        max_gap=args.max_gap,
        max_line_gap=args.max_line_gap,
        limit=args.limit,
    )
    if not words:
        raise SystemExit("Query did not contain any Hebrew words.")
    if not results:
        print("No matches found.")
        return
    for result in results:
        print(f"{result['tractate']} {result['page']}")
        print(f"  positions: {result['positions']}")
        for excerpt_line in result["excerpt"]:
            print(f"  {excerpt_line['line_number']}: {excerpt_line['text']}")


if __name__ == "__main__":
    main()
