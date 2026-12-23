window.QUARRY_CONFIG = {
  DEFAULT_API_BASE_URL: "",
  FORCE_API_MODE: true,
  DEFAULT_GOOGLE_CLIENT_ID: "",
  DEFAULT_GH_REPO: "UmairYousafzia/portal",
  DEFAULT_GH_BRANCH: "main",
  STORAGE_API_KEY: "quarry_api_base_url",
  STORAGE_TOKEN_KEY: "quarry_auth_token",
  STORAGE_GOOGLE_CID_KEY: "quarry_google_client_id",
  STORAGE_GH_REPO_KEY: "quarry_gh_repo",
  STORAGE_GH_BRANCH_KEY: "quarry_gh_branch",
  STORAGE_GH_TOKEN_KEY: "quarry_gh_token",
};

window.QuarryConfig = {
  getApiBaseUrl() {
    const saved = localStorage.getItem(window.QUARRY_CONFIG.STORAGE_API_KEY);
    const raw = saved !== null ? saved : window.QUARRY_CONFIG.DEFAULT_API_BASE_URL;
    return String(raw || "").trim().replace(/\/+$/, "");
  },
  setApiBaseUrl(url) {
    const clean = String(url || "").trim().replace(/\/+$/, "");
    localStorage.setItem(window.QUARRY_CONFIG.STORAGE_API_KEY, clean);
    return clean;
  },
  isApiMode() {
    return window.QUARRY_CONFIG.FORCE_API_MODE === true || Boolean(this.getApiBaseUrl());
  },
  getToken() {
    return localStorage.getItem(window.QUARRY_CONFIG.STORAGE_TOKEN_KEY) || "";
  },
  setToken(token) {
    if (token) {
      localStorage.setItem(window.QUARRY_CONFIG.STORAGE_TOKEN_KEY, token);
    } else {
      localStorage.removeItem(window.QUARRY_CONFIG.STORAGE_TOKEN_KEY);
    }
  },
  getGoogleClientId() {
    const saved = localStorage.getItem(window.QUARRY_CONFIG.STORAGE_GOOGLE_CID_KEY);
    const raw = saved !== null ? saved : window.QUARRY_CONFIG.DEFAULT_GOOGLE_CLIENT_ID;
    return String(raw || "").trim();
  },
  setGoogleClientId(clientId) {
    const clean = String(clientId || "").trim();
    localStorage.setItem(window.QUARRY_CONFIG.STORAGE_GOOGLE_CID_KEY, clean);
    return clean;
  },
  detectGitHubRepo() {
    const hostMatch = window.location.hostname.match(/^([^.]+)\.github\.io$/i);
    if (!hostMatch) return "";
    const owner = hostMatch[1];
    const seg = window.location.pathname.split("/").filter(Boolean)[0] || "";
    return seg ? `${owner}/${seg}` : `${owner}/${owner}.github.io`;
  },
  getGitHubConfig() {
    const savedRepo = localStorage.getItem(window.QUARRY_CONFIG.STORAGE_GH_REPO_KEY);
    const repo = (savedRepo || this.detectGitHubRepo() || window.QUARRY_CONFIG.DEFAULT_GH_REPO).trim();
    const branch = (localStorage.getItem(window.QUARRY_CONFIG.STORAGE_GH_BRANCH_KEY) || window.QUARRY_CONFIG.DEFAULT_GH_BRANCH).trim() || "main";
    const token = (localStorage.getItem(window.QUARRY_CONFIG.STORAGE_GH_TOKEN_KEY) || "").trim();
    return { repo, branch, token };
  },
  setGitHubConfig({ repo, branch, token }) {
    if (repo !== undefined) {
      localStorage.setItem(window.QUARRY_CONFIG.STORAGE_GH_REPO_KEY, String(repo || "").trim());
    }
    if (branch !== undefined) {
      localStorage.setItem(window.QUARRY_CONFIG.STORAGE_GH_BRANCH_KEY, String(branch || "main").trim() || "main");
    }
    if (token !== undefined) {
      const cleanToken = String(token || "").trim();
      if (cleanToken) {
        localStorage.setItem(window.QUARRY_CONFIG.STORAGE_GH_TOKEN_KEY, cleanToken);
      } else {
        localStorage.removeItem(window.QUARRY_CONFIG.STORAGE_GH_TOKEN_KEY);
      }
    }
    return this.getGitHubConfig();
  },
  hasGitHubRunner() {
    const cfg = this.getGitHubConfig();
    return Boolean(cfg.repo && cfg.token);
  },
};
