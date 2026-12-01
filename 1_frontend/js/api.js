const IS_GITHUB_PAGES = window.location.hostname.includes("github.io");
const LOCAL_API_URL = "http://localhost:8000/api/dashboard";
const CLOUD_API_URL = window.GITPULSE_API_BASE_URL || "https://gitpulse-api-dwhl.onrender.com/api/dashboard";
const STATIC_JSON_URL = new URL("./js/mock_data.json", window.location.href).href;
const IS_LOCAL_HOST = ["localhost", "127.0.0.1"].includes(window.location.hostname);

function configureRetrievalLabels(retrievalMode) {
  const semanticOption = document.querySelector('#retrieval-model option[value="semantic"]');
  const spotlightHeading = document.getElementById("spotlight-heading");
  const semanticScoreLabel = document.getElementById("semantic-score-label");
  if (retrievalMode === "concept_tfidf" || retrievalMode === "static_sample") {
    const suffix = retrievalMode === "static_sample" ? "sample" : "fallback";
    if (semanticOption) semanticOption.textContent = `Concept-Expanded TF-IDF ${suffix}`;
    if (spotlightHeading) spotlightHeading.textContent = "Top Concept-Expanded Matches";
    if (semanticScoreLabel) semanticScoreLabel.textContent = "Concept-Expanded TF-IDF Similarity";
  } else if (retrievalMode === "dense") {
    if (semanticOption) semanticOption.textContent = "Main: Sentence Transformer (Semantic)";
    if (spotlightHeading) spotlightHeading.textContent = "✦ Top Semantic Matches (Sentence Transformer)";
    if (semanticScoreLabel) semanticScoreLabel.textContent = "Sentence Transformer Cosine";
  }
}

async function loadDashboardData(username = "", query = "") {
  const dot = document.getElementById("conn-dot");
  const label = document.getElementById("conn-label");
  const baseApi = window.GITPULSE_API_BASE_URL || (IS_LOCAL_HOST ? LOCAL_API_URL : CLOUD_API_URL);

  if (baseApi) {
    try {
      const url = new URL(baseApi);
      if (username) url.searchParams.set("username", username);
      if (query) url.searchParams.set("query", query);
      const response = await fetch(url, { signal: AbortSignal.timeout(60000) });
      if (!response.ok) throw new Error("API unavailable");
      const data = await response.json();

      if (dot) dot.className = "status-dot";
      if (label) {
        label.textContent = data.demo_mode
          ? `Render Demo · ${data.kpis?.active_repos_tracked || "sample"} repos`
          : "PostgreSQL Catalog API";
      }
      configureRetrievalLabels(data.retrieval_mode);
      return data;
    } catch (_) {
      // Fallback to static snapshot
    }
  }

  const snapshotResponse = await fetch(STATIC_JSON_URL, { cache: "no-store" });
  const snapshotData = await snapshotResponse.json();

  if (dot) dot.className = "status-dot snapshot";
  if (label) {
    label.textContent = IS_LOCAL_HOST
      ? "Gold Snapshot · Local API unavailable"
      : IS_GITHUB_PAGES
        ? "Gold Snapshot · GitHub Pages API unavailable"
        : "Render Demo · API unavailable, showing static sample";
  }
  configureRetrievalLabels("static_sample");
  return snapshotData;
}
