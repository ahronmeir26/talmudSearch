# Talmud Word Index

This workspace downloads the Babylonian Talmud from `sefaria.org` using the Hebrew `Wikisource Talmud Bavli` version and builds a compressed hashed word index keyed to tractate, page, and line. The app runtime is now Node-based and deployable to Vercel.

## Files

- `build_sefaria_talmud_index.py`: downloader + index builder
- `search_talmud.py`: ordered multi-word proximity search CLI
- `server.js`: tiny local Node web server
- `api/search.js`: Vercel Node API route
- `lib/search.js`: Node search engine over the compressed SQLite index
- `public/index.html`: browser UI
- `data/raw/`: raw JSON payloads per tractate and amud
- `data/talmud_word_index.sqlite`: SQLite word index
- `data/summary.json`: corpus totals

## SQLite Schema

### `tractates`

- `tractate`
- `total_amudim`
- `downloaded_at`

### `pages`

- `page_id`
- `tractate`
- `amud_index`
- `page`
- `ref`
- `line_count`

### `vocabulary`

- `word_id`
- `word`: normalized Hebrew word
- `word_hash`: SHA-256 of the normalized Hebrew word
- `occurrences_count`
- `postings_blob`: compressed postings list for every occurrence of the word

## Example Queries

Find occurrences of a word:

```sh
sqlite3 data/talmud_word_index.sqlite \
  "SELECT word_id, occurrences_count FROM vocabulary WHERE word='שמע';"
```

Find by word hash:

```sh
sqlite3 data/talmud_word_index.sqlite \
  "SELECT word_id, occurrences_count FROM vocabulary WHERE word_hash='YOUR_SHA256_HASH';"
```

Count occurrences of a word:

```sh
sqlite3 data/talmud_word_index.sqlite \
  "SELECT occurrences_count FROM vocabulary WHERE word='שמע';"
```

Ordered proximity search:

```sh
python3 search_talmud.py "מאימתי קורין את שמע" --max-gap 2 --max-line-gap 1 --limit 5
```

Run the local Node web app:

```sh
npm install
npm run dev
```

Then open `http://127.0.0.1:3000/` or query the JSON API directly:

```sh
curl "http://127.0.0.1:3000/api/search?q=מאימתי+קורין+את+שמע&max_gap=2&max_line_gap=1&limit=5"
```

## Vercel

The project is structured for Vercel:

- `public/index.html` serves the UI
- `api/search.js` serves the JSON API
- `vercel.json` adds support for mounting the app under `/talmudSearch`

This means:

- Direct Vercel domain:
  - `/`
  - `/api/search`
- Mounted main-domain prefix:
  - `/talmudSearch`
  - `/talmudSearch/api/search`

To mount it under your main domain without creating root routes there, proxy only the `/talmudSearch` prefix to this Vercel project.

## Notes

- The index uses Sefaria's `Daf` / `Line` structure from the API response.
- The compressed database still stores every word occurrence; duplicates are not collapsed away.
- To make the file small, occurrences are encoded into `vocabulary.postings_blob` instead of one SQLite row per occurrence.
- Some terminal amudim in the source payload are empty and are preserved as zero-line pages.
- `Tamid` is especially sparse in this source/version and many early pages come back empty from Sefaria.
