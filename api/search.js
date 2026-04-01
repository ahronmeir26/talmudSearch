const { runSearch } = require("../lib/search");

module.exports = async function handler(req, res) {
  try {
    const query = typeof req.query.q === "string" ? req.query.q : "";
    const maxGap = Number.parseInt(req.query.max_gap || "2", 10);
    const maxLineGap = Number.parseInt(req.query.max_line_gap || "1", 10);
    const limit = Number.parseInt(req.query.limit || "10", 10);

    const { words, results } = await runSearch(query, {
      maxGap: Number.isFinite(maxGap) ? maxGap : 2,
      maxLineGap: Number.isFinite(maxLineGap) ? maxLineGap : 1,
      limit: Number.isFinite(limit) ? limit : 10
    });

    if (words.length === 0) {
      res.status(400).json({ error: "Query did not contain any Hebrew words." });
      return;
    }

    res.status(200).json({
      query,
      words,
      max_gap: maxGap,
      max_line_gap: maxLineGap,
      limit,
      results
    });
  } catch (error) {
    res.status(500).json({ error: error instanceof Error ? error.message : "Search failed" });
  }
};
