/* global importScripts, loadPyodide */
let enginePromise;
let bot;
let botDifficulty;

function loadSearch(forPlay) {
  if (!enginePromise) {
    enginePromise = (async () => {
      importScripts("https://cdn.jsdelivr.net/pyodide/v0.29.0/full/pyodide.js");
      const python = await loadPyodide({
        indexURL: "https://cdn.jsdelivr.net/pyodide/v0.29.0/full/",
      });
      const files = ["engine.py", "search.py"];
      if (forPlay) files.push("ghq_gen3.py");
      const sources = await Promise.all(
        files.map(async (name) => {
          const response = await fetch(`/${name}`, { cache: "no-cache" });
          if (!response.ok)
            throw new Error(`Could not load ${name} (${response.status})`);
          return [name, await response.text()];
        })
      );
      for (const [name, source] of sources) python.FS.writeFile(name, source);
      return python.pyimport(forPlay ? "ghq_gen3" : "search");
    })();
  }
  return enginePromise;
}

self.onmessage = async ({ data: { id, state, options } }) => {
  try {
    // BotClient and CpuAnalysisClient each own their own worker. Only
    // playing a game loads the Gen 3 policy or keeps a game history.
    const forPlay = "difficulty" in options;
    const search = await loadSearch(forPlay);
    if (forPlay) {
      if (!bot || botDifficulty !== options.difficulty) {
        bot?.destroy();
        const seed = crypto.getRandomValues(new Uint32Array(1))[0];
        bot = search.create_browser_bot(options.difficulty, seed);
        botDifficulty = options.difficulty;
      }
      const result = JSON.parse(bot(state, options.turn, options.timeMs));
      self.postMessage({ id, type: "result", result });
      return;
    }
    const progress = (json) => {
      self.postMessage({ id, type: "progress", result: JSON.parse(json) });
    };
    const json = search.analyze_json(
      state,
      options.timeMs,
      options.maxDepth,
      options.beamWidth,
      options.multiPv,
      progress
    );
    self.postMessage({ id, type: "result", result: JSON.parse(json) });
  } catch (error) {
    self.postMessage({
      id,
      type: "error",
      error: String(error?.message || error),
    });
  }
};
