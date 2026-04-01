const fs = require("fs");
const path = require("path");
const initSqlJs = require("sql.js");

const DATA_DIR = path.join(process.cwd(), "data");
const DB_PATH = path.join(DATA_DIR, "talmud_word_index.sqlite");
const RAW_DIR = path.join(DATA_DIR, "raw");
const HEBREW_WORD_RE = /[\u05d0-\u05ea]+(?:['׳][\u05d0-\u05ea]+)?/gu;
const TAG_RE = /<[^>]+>/g;

let dbPromise;

function cleanText(text) {
  const withoutTags = text.replace(TAG_RE, " ");
  const unescaped = withoutTags
    .replaceAll("&lt;", "<")
    .replaceAll("&gt;", ">")
    .replaceAll("&amp;", "&")
    .replaceAll("&quot;", "\"")
    .replaceAll("&#39;", "'");
  return unescaped.normalize("NFKD").replace(/\p{M}/gu, "").normalize("NFC");
}

function iterWords(text) {
  return cleanText(text).match(HEBREW_WORD_RE) || [];
}

function normalizeQuery(query) {
  return iterWords(query);
}

function decodeVarints(buffer) {
  const bytes = buffer instanceof Uint8Array ? buffer : new Uint8Array(buffer);
  const values = [];
  let value = 0;
  let shift = 0;
  for (const byte of bytes) {
    value |= (byte & 0x7f) << shift;
    if (byte & 0x80) {
      shift += 7;
      continue;
    }
    values.push(value);
    value = 0;
    shift = 0;
  }
  if (shift !== 0) {
    throw new Error("Truncated varint stream");
  }
  return values;
}

function decodePostingsBlob(blob) {
  const values = decodeVarints(blob);
  const postings = [];
  let pageId = 0;
  let lineNumber = 0;
  let pageWordPosition = 0;
  for (let i = 0; i < values.length; i += 3) {
    const pageDelta = values[i];
    const lineValue = values[i + 1];
    const posValue = values[i + 2];
    pageId += pageDelta;
    if (pageDelta === 0) {
      lineNumber += lineValue;
      pageWordPosition += posValue;
    } else {
      lineNumber = lineValue;
      pageWordPosition = posValue;
    }
    postings.push([pageId, pageWordPosition, lineNumber]);
  }
  return postings;
}

async function getDb() {
  if (!dbPromise) {
    dbPromise = (async () => {
      const SQL = await initSqlJs({
        locateFile: (file) => path.join(process.cwd(), "node_modules", "sql.js", "dist", file)
      });
      const fileBuffer = fs.readFileSync(DB_PATH);
      return new SQL.Database(fileBuffer);
    })();
  }
  return dbPromise;
}

function getSingleBlob(db, word) {
  const statement = db.prepare("SELECT postings_blob FROM vocabulary WHERE word = ?");
  try {
    statement.bind([word]);
    if (!statement.step()) {
      return null;
    }
    const row = statement.getAsObject();
    return row.postings_blob || null;
  } finally {
    statement.free();
  }
}

function loadPostings(db, words) {
  const byWord = new Map();
  const neededPageIds = new Set();

  for (const word of words) {
    const blob = getSingleBlob(db, word);
    const byPage = new Map();
    if (blob) {
      for (const [pageId, pageWordPosition, lineNumber] of decodePostingsBlob(blob)) {
        if (!byPage.has(pageId)) {
          byPage.set(pageId, []);
        }
        byPage.get(pageId).push([pageWordPosition, lineNumber, pageWordPosition]);
        neededPageIds.add(pageId);
      }
    }
    byWord.set(word, byPage);
  }

  const pageLookup = new Map();
  if (neededPageIds.size > 0) {
    const pageIds = [...neededPageIds].sort((a, b) => a - b);
    const sql = `SELECT page_id, tractate, page FROM pages WHERE page_id IN (${pageIds.join(",")})`;
    const statement = db.prepare(sql);
    try {
      while (statement.step()) {
        const row = statement.getAsObject();
        pageLookup.set(row.page_id, [row.tractate, row.page]);
      }
    } finally {
      statement.free();
    }
  }

  return { byWord, pageLookup };
}

function findPageMatches(positionsPerWord, maxGap, maxLineGap) {
  if (positionsPerWord.length === 0) {
    return [];
  }

  const laterPositions = positionsPerWord.slice(1).map((group) => group.map((entry) => entry[0]));
  const matches = [];

  for (const first of positionsPerWord[0]) {
    const chain = [first];
    let [prevPos, prevLine] = first;
    let valid = true;

    for (let groupIndex = 0; groupIndex < positionsPerWord.length - 1; groupIndex += 1) {
      const group = positionsPerWord[groupIndex + 1];
      const posOnly = laterPositions[groupIndex];
      const lowerBound = prevPos + 1;
      let index = bisectLeft(posOnly, lowerBound);
      let chosen = null;
      while (index < group.length) {
        const candidate = group[index];
        const [candidatePos, candidateLine] = candidate;
        if (candidatePos - prevPos - 1 > maxGap) {
          break;
        }
        if (Math.abs(candidateLine - prevLine) <= maxLineGap) {
          chosen = candidate;
          break;
        }
        index += 1;
      }
      if (!chosen) {
        valid = false;
        break;
      }
      chain.push(chosen);
      [prevPos, prevLine] = chosen;
    }

    if (valid) {
      matches.push(chain);
    }
  }

  return matches;
}

function bisectLeft(values, target) {
  let left = 0;
  let right = values.length;
  while (left < right) {
    const mid = Math.floor((left + right) / 2);
    if (values[mid] < target) {
      left = mid + 1;
    } else {
      right = mid;
    }
  }
  return left;
}

function loadPageLines(tractate, page) {
  const rawPath = path.join(RAW_DIR, tractate.replaceAll(" ", "_"), `${page}.json`);
  const payload = JSON.parse(fs.readFileSync(rawPath, "utf8"));
  return (payload.he || []).map((line) => cleanText(line));
}

function formatResult(tractate, page, match) {
  const lines = loadPageLines(tractate, page);
  const lineNumbers = match.map((item) => item[1]);
  const startLine = Math.max(1, Math.min(...lineNumbers) - 1);
  const endLine = Math.min(lines.length, Math.max(...lineNumbers) + 1);
  const excerpt = [];
  for (let lineNumber = startLine; lineNumber <= endLine; lineNumber += 1) {
    excerpt.push({ line_number: lineNumber, text: lines[lineNumber - 1] });
  }
  return {
    tractate,
    page,
    positions: match.map((item) => item[0]),
    excerpt
  };
}

async function runSearch(query, { maxGap = 2, maxLineGap = 1, limit = 10 } = {}) {
  const words = normalizeQuery(query);
  if (words.length === 0) {
    return { words: [], results: [] };
  }

  const db = await getDb();
  const { byWord, pageLookup } = loadPostings(db, words);
  let commonPages = new Set(byWord.get(words[0]).keys());
  for (const word of words.slice(1)) {
    const pageIds = new Set(byWord.get(word).keys());
    commonPages = new Set([...commonPages].filter((pageId) => pageIds.has(pageId)));
  }

  const results = [];
  const sortedPageIds = [...commonPages].sort((a, b) => a - b);
  for (const pageId of sortedPageIds) {
    const [tractate, page] = pageLookup.get(pageId);
    const positionsPerWord = words.map((word) => byWord.get(word).get(pageId));
    const matches = findPageMatches(positionsPerWord, maxGap, maxLineGap);
    for (const match of matches) {
      if (results.length >= limit) {
        return { words, results };
      }
      results.push(formatResult(tractate, page, match));
    }
  }

  return { words, results };
}

module.exports = {
  cleanText,
  normalizeQuery,
  runSearch
};
