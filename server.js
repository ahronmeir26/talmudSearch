const fs = require("fs");
const http = require("http");
const path = require("path");
const { URL } = require("url");
const { runSearch } = require("./lib/search");

const PORT = Number.parseInt(process.env.PORT || "3000", 10);
const HOST = process.env.HOST || "127.0.0.1";
const INDEX_PATH = path.join(__dirname, "public", "index.html");

function sendJson(res, statusCode, payload) {
  const body = JSON.stringify(payload);
  res.writeHead(statusCode, {
    "Content-Type": "application/json; charset=utf-8",
    "Content-Length": Buffer.byteLength(body)
  });
  res.end(body);
}

function sendHtml(res, statusCode, body) {
  res.writeHead(statusCode, {
    "Content-Type": "text/html; charset=utf-8",
    "Content-Length": Buffer.byteLength(body)
  });
  res.end(body);
}

const server = http.createServer(async (req, res) => {
  try {
    const url = new URL(req.url, `http://${req.headers.host || "localhost"}`);
    if (url.pathname === "/") {
      sendHtml(res, 200, fs.readFileSync(INDEX_PATH, "utf8"));
      return;
    }
    if (url.pathname === "/api/search") {
      const query = url.searchParams.get("q") || "";
      const maxGap = Number.parseInt(url.searchParams.get("max_gap") || "2", 10);
      const maxLineGap = Number.parseInt(url.searchParams.get("max_line_gap") || "1", 10);
      const limit = Number.parseInt(url.searchParams.get("limit") || "10", 10);
      const { words, results } = await runSearch(query, { maxGap, maxLineGap, limit });
      if (words.length === 0) {
        sendJson(res, 400, { error: "Query did not contain any Hebrew words." });
        return;
      }
      sendJson(res, 200, {
        query,
        words,
        max_gap: maxGap,
        max_line_gap: maxLineGap,
        limit,
        results
      });
      return;
    }
    sendJson(res, 404, { error: "Not found" });
  } catch (error) {
    sendJson(res, 500, { error: error instanceof Error ? error.message : "Request failed" });
  }
});

server.listen(PORT, HOST, () => {
  console.log(`Serving on http://${HOST}:${PORT}`);
});
