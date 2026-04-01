#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from search_talmud import run_search

HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Talmud Search</title>
  <style>
    :root {
      --bg: #f4efe5;
      --paper: #fffaf0;
      --ink: #1c1a17;
      --muted: #6c6255;
      --accent: #8a3b12;
      --border: #d8c9b2;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: Georgia, "Times New Roman", serif;
      background: radial-gradient(circle at top, #fbf6ea, var(--bg));
      color: var(--ink);
    }
    main {
      max-width: 960px;
      margin: 0 auto;
      padding: 32px 20px 64px;
    }
    h1 {
      margin: 0 0 8px;
      font-size: clamp(2rem, 4vw, 3.5rem);
      letter-spacing: 0.02em;
    }
    p {
      margin: 0 0 18px;
      color: var(--muted);
      line-height: 1.5;
    }
    form {
      display: grid;
      gap: 12px;
      margin: 24px 0 28px;
      background: rgba(255, 250, 240, 0.9);
      border: 1px solid var(--border);
      border-radius: 18px;
      padding: 18px;
      box-shadow: 0 12px 30px rgba(84, 61, 32, 0.08);
    }
    .row {
      display: grid;
      gap: 12px;
      grid-template-columns: 1fr;
    }
    @media (min-width: 720px) {
      .row { grid-template-columns: 1fr 140px 140px 120px; }
    }
    input, button {
      border-radius: 12px;
      border: 1px solid var(--border);
      padding: 14px 16px;
      font: inherit;
    }
    input[type="text"] {
      font-size: 1.1rem;
      direction: rtl;
      background: #fffdfa;
    }
    input[type="number"] {
      background: #fffdfa;
    }
    button {
      background: var(--accent);
      color: white;
      cursor: pointer;
      border-color: transparent;
      font-weight: 600;
    }
    button:disabled { opacity: 0.7; cursor: wait; }
    .meta {
      margin: 10px 0 18px;
      color: var(--muted);
      min-height: 24px;
    }
    .results {
      display: grid;
      gap: 16px;
    }
    .card {
      background: var(--paper);
      border: 1px solid var(--border);
      border-radius: 18px;
      padding: 18px;
      box-shadow: 0 8px 24px rgba(84, 61, 32, 0.06);
    }
    .card h2 {
      margin: 0 0 10px;
      font-size: 1.15rem;
    }
    .positions {
      color: var(--muted);
      margin-bottom: 12px;
      font-size: 0.95rem;
    }
    .line {
      direction: rtl;
      text-align: right;
      line-height: 1.75;
      padding: 6px 0;
      border-top: 1px solid rgba(216, 201, 178, 0.55);
    }
    .line:first-of-type { border-top: 0; }
    .line-number {
      color: var(--accent);
      margin-left: 10px;
      font-weight: 700;
    }
    .error { color: #8b1e1e; }
  </style>
</head>
<body>
  <main>
    <h1>Talmud Search</h1>
    <p>Ordered multi-word proximity search over the local Bavli index.</p>
    <form id="search-form">
      <div class="row">
        <input id="query" name="q" type="text" placeholder="מאימתי קורין את שמע" required>
        <input id="max-gap" name="max_gap" type="number" min="0" value="2" title="Max word gap">
        <input id="max-line-gap" name="max_line_gap" type="number" min="0" value="1" title="Max line gap">
        <input id="limit" name="limit" type="number" min="1" max="100" value="10" title="Limit">
      </div>
      <button id="submit" type="submit">Search</button>
    </form>
    <div id="meta" class="meta"></div>
    <div id="results" class="results"></div>
  </main>
  <script>
    const form = document.getElementById('search-form');
    const submit = document.getElementById('submit');
    const meta = document.getElementById('meta');
    const results = document.getElementById('results');

    function escapeHtml(value) {
      return value
        .replaceAll('&', '&amp;')
        .replaceAll('<', '&lt;')
        .replaceAll('>', '&gt;')
        .replaceAll('"', '&quot;');
    }

    function renderResults(payload) {
      results.innerHTML = '';
      meta.classList.remove('error');
      meta.textContent = `Query words: ${payload.words.join(' ')} | Matches: ${payload.results.length}`;
      if (!payload.results.length) {
        results.innerHTML = '<div class="card">No matches found.</div>';
        return;
      }
      for (const result of payload.results) {
        const card = document.createElement('article');
        card.className = 'card';
        const excerpt = result.excerpt.map((line) => `
          <div class="line">
            <span class="line-number">${line.line_number}</span>
            <span>${escapeHtml(line.text)}</span>
          </div>
        `).join('');
        card.innerHTML = `
          <h2>${escapeHtml(result.tractate)} ${escapeHtml(result.page)}</h2>
          <div class="positions">Word positions: ${result.positions.join(', ')}</div>
          ${excerpt}
        `;
        results.appendChild(card);
      }
    }

    async function runSearch(event) {
      event.preventDefault();
      submit.disabled = true;
      meta.classList.remove('error');
      meta.textContent = 'Searching...';
      results.innerHTML = '';
      const params = new URLSearchParams({
        q: document.getElementById('query').value,
        max_gap: document.getElementById('max-gap').value,
        max_line_gap: document.getElementById('max-line-gap').value,
        limit: document.getElementById('limit').value,
      });
      try {
        const response = await fetch(`/api/search?${params.toString()}`);
        const payload = await response.json();
        if (!response.ok) {
          throw new Error(payload.error || 'Search failed');
        }
        renderResults(payload);
      } catch (error) {
        meta.classList.add('error');
        meta.textContent = error.message;
      } finally {
        submit.disabled = false;
      }
    }

    form.addEventListener('submit', runSearch);
  </script>
</body>
</html>
"""


class TalmudSearchHandler(BaseHTTPRequestHandler):
    data_dir = Path("data")

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        if parsed.path == "/":
            self.respond_html(HTML)
            return
        if parsed.path == "/api/search":
            self.handle_search(parsed.query)
            return
        self.respond_json({"error": "Not found"}, status=HTTPStatus.NOT_FOUND)

    def handle_search(self, query_string: str) -> None:
        params = parse_qs(query_string)
        query = params.get("q", [""])[0]
        max_gap = int(params.get("max_gap", ["2"])[0])
        max_line_gap = int(params.get("max_line_gap", ["1"])[0])
        limit = int(params.get("limit", ["10"])[0])
        words, results = run_search(
            self.data_dir,
            query,
            max_gap=max_gap,
            max_line_gap=max_line_gap,
            limit=limit,
        )
        if not words:
            self.respond_json({"error": "Query did not contain any Hebrew words."}, status=HTTPStatus.BAD_REQUEST)
            return
        self.respond_json(
            {
                "query": query,
                "words": words,
                "max_gap": max_gap,
                "max_line_gap": max_line_gap,
                "limit": limit,
                "results": results,
            }
        )

    def respond_html(self, payload: str, status: HTTPStatus = HTTPStatus.OK) -> None:
        encoded = payload.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def respond_json(self, payload: dict, status: HTTPStatus = HTTPStatus.OK) -> None:
        encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def log_message(self, format: str, *args: object) -> None:
        return


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run a tiny local web UI for Talmud search.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--data-dir", default="data")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    TalmudSearchHandler.data_dir = Path(args.data_dir)
    server = ThreadingHTTPServer((args.host, args.port), TalmudSearchHandler)
    print(f"Serving on http://{args.host}:{args.port}")
    server.serve_forever()


if __name__ == "__main__":
    main()
