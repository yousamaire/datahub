window.QuarryAPI = (() => {
  const STATIC_USERS_KEY = "quarry_static_users_v1";
  const STATIC_RECORDS_KEY = "quarry_static_records_v1";
  const STATIC_SESSION_KEY = "quarry_static_session_v1";

  const ROLE_DEFAULT_PERMISSIONS = {
    admin: {
      view_records: true,
      run_scraper: true,
      export_csv: true,
      show_metrics: true,
      show_access_pill: true,
      manage_users: true,
      manage_settings: true,
    },
    manager: {
      view_records: true,
      run_scraper: true,
      export_csv: true,
      show_metrics: true,
      show_access_pill: true,
      manage_users: false,
      manage_settings: false,
    },
    user: {
      view_records: true,
      run_scraper: true,
      export_csv: true,
      show_metrics: true,
      show_access_pill: false,
      manage_users: false,
      manage_settings: false,
    },
    viewer: {
      view_records: true,
      run_scraper: false,
      export_csv: false,
      show_metrics: false,
      show_access_pill: false,
      manage_users: false,
      manage_settings: false,
    },
  };

  function normalizePermissions(role, rawPerms) {
    const base = { ...(ROLE_DEFAULT_PERMISSIONS[role] || ROLE_DEFAULT_PERMISSIONS.user) };
    if (rawPerms && typeof rawPerms === "object") {
      for (const k of Object.keys(base)) {
        if (k in rawPerms) base[k] = Boolean(rawPerms[k]);
      }
    }
    if (role === "admin") {
      for (const k of Object.keys(base)) base[k] = true;
    }
    return base;
  }

  function hasPermission(user, key) {
    if (!user) return false;
    if (user.role === "admin") return true;
    return Boolean(user.permissions && user.permissions[key]);
  }

  // Netlify Function proxy lets the shared GitHub token stay server-side,
  // so individual users never need to configure anything.
  function proxyAvailable() {
    return /(^|\.)netlify\.app$/i.test(window.location.hostname);
  }

  function runnerAvailable() {
    return window.QuarryConfig.hasGitHubRunner() || proxyAvailable();
  }

  async function proxyCall(payload) {
    const res = await fetch("/.netlify/functions/github-proxy", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(data.error || `Runner request failed (HTTP ${res.status}).`);
    }
    return data;
  }

  async function hashPassword(password, salt) {
    const input = `${salt}:${password}`;
    if (window.crypto && window.crypto.subtle) {
      const enc = new TextEncoder().encode(input);
      const buf = await window.crypto.subtle.digest("SHA-256", enc);
      return Array.from(new Uint8Array(buf))
        .map((b) => b.toString(16).padStart(2, "0"))
        .join("");
    }
    let h = 2166136261;
    for (let i = 0; i < input.length; i++) {
      h ^= input.charCodeAt(i);
      h = Math.imul(h, 16777619);
    }
    return `fnv_${(h >>> 0).toString(16)}`;
  }

  function randomHex(len = 16) {
    const arr = new Uint8Array(len);
    if (window.crypto && window.crypto.getRandomValues) {
      window.crypto.getRandomValues(arr);
    } else {
      for (let i = 0; i < len; i++) arr[i] = Math.floor(Math.random() * 256);
    }
    return Array.from(arr)
      .map((b) => b.toString(16).padStart(2, "0"))
      .join("");
  }

  function sanitizeUser(u) {
    const role = ROLE_DEFAULT_PERMISSIONS[u.role] ? u.role : "user";
    return {
      username: u.username,
      full_name: u.full_name || u.username,
      email: u.email || "",
      role,
      status: u.status || "active",
      auth_provider: u.auth_provider || "google",
      permissions: normalizePermissions(role, u.permissions),
      max_records: u.max_records ?? null,
      can_paginate: Boolean(u.can_paginate),
      per_page: Number(u.per_page || 50),
      created_at: u.created_at || "",
      updated_at: u.updated_at || "",
    };
  }

  function decodeJwtPayload(token) {
    const parts = String(token || "").split(".");
    if (parts.length !== 3) throw new Error("Invalid Google token.");
    const b64 = parts[1].replace(/-/g, "+").replace(/_/g, "/");
    const padded = b64 + "=".repeat((4 - (b64.length % 4)) % 4);
    const jsonStr = decodeURIComponent(
      atob(padded)
        .split("")
        .map((c) => `%${c.charCodeAt(0).toString(16).padStart(2, "0")}`)
        .join("")
    );
    return JSON.parse(jsonStr);
  }

  async function ensureStaticUsers() {
    let localUsers = {};
    const raw = localStorage.getItem(STATIC_USERS_KEY);
    if (raw) {
      try {
        const parsed = JSON.parse(raw);
        if (parsed && parsed.users) localUsers = parsed.users;
      } catch (_e) {
        // Ignore corrupt cache
      }
    }

    // Fetch public allowlist file (if present) so admin-added users work across devices
    let remoteUsers = {};
    try {
      const resp = await fetch("./data/users.json", { cache: "no-store" });
      if (resp.ok) {
        const parsed = await resp.json();
        if (parsed && parsed.users && typeof parsed.users === "object") {
          remoteUsers = parsed.users;
        }
      }
    } catch (_e) {
      // Offline / file:// fallback
    }

    // Remote users.json (admin's shared source of truth) wins over stale localStorage cache
    const merged = { ...localUsers, ...remoteUsers };
    if (!merged.admin) {
      const now = new Date().toISOString();
      merged.admin = {
        username: "admin",
        full_name: "Portal Administrator",
        email: "admin@quarry.local",
        auth_provider: "google",
        role: "admin",
        status: "active",
        permissions: normalizePermissions("admin"),
        max_records: null,
        can_paginate: true,
        per_page: 50,
        created_at: now,
        updated_at: now,
      };
    }

    const result = { users: merged };
    localStorage.setItem(STATIC_USERS_KEY, JSON.stringify(result));
    return result;
  }

  function saveStaticUsers(data) {
    localStorage.setItem(STATIC_USERS_KEY, JSON.stringify(data));
  }

  async function commitJsonToGitHub(filePath, obj, commitMessage) {
    const jsonText = JSON.stringify(obj, null, 2) + "\n";
    const bytes = new TextEncoder().encode(jsonText);
    let binary = "";
    for (let i = 0; i < bytes.length; i++) binary += String.fromCharCode(bytes[i]);
    const contentB64 = btoa(binary);

    // Managed mode: token lives in the Netlify Function env, not in the browser
    if (!window.QuarryConfig.hasGitHubRunner() && proxyAvailable()) {
      await proxyCall({
        action: "commit",
        path: filePath,
        content: contentB64,
        message: commitMessage,
      });
      return true;
    }

    if (!window.QuarryConfig.hasGitHubRunner()) return false;
    const cfg = window.QuarryConfig.getGitHubConfig();
    const apiUrl = `https://api.github.com/repos/${cfg.repo}/contents/${filePath}`;
    const headers = {
      Accept: "application/vnd.github+json",
      Authorization: `Bearer ${cfg.token}`,
      "Content-Type": "application/json",
    };

    let sha = undefined;
    try {
      const getRes = await fetch(`${apiUrl}?ref=${encodeURIComponent(cfg.branch)}`, {
        headers,
        cache: "no-store",
      });
      if (getRes.ok) {
        const meta = await getRes.json();
        sha = meta.sha;
      }
    } catch (_e) {
      // File may not exist yet
    }

    const putRes = await fetch(apiUrl, {
      method: "PUT",
      headers,
      body: JSON.stringify({
        message: commitMessage,
        content: contentB64,
        branch: cfg.branch,
        ...(sha ? { sha } : {}),
      }),
    });
    if (!putRes.ok) {
      const err = await putRes.json().catch(() => ({}));
      throw new Error(err.message || `Sync failed (HTTP ${putRes.status}).`);
    }
    return true;
  }

  function buildPublicUsersDirectory(usersMap) {
    const out = {};
    for (const [uname, u] of Object.entries(usersMap || {})) {
      // Never publish password hashes or built-in fallback admin credentials to public/data/users.json
      if (uname === "admin" && !u.email.includes("@gmail.com") && u.email === "admin@quarry.local") {
        continue;
      }
      out[uname] = sanitizeUser(u);
    }
    return { users: out };
  }

  async function syncUsersToGitHubIfConfigured(usersMap, note) {
    if (!runnerAvailable()) return false;
    try {
      await commitJsonToGitHub(
        "public/data/users.json",
        buildPublicUsersDirectory(usersMap),
        `chore: ${note}`
      );
      return true;
    } catch (_e) {
      return false;
    }
  }

  async function ensureStaticRecords() {
    let localData = { records: [], batches: [] };
    const raw = localStorage.getItem(STATIC_RECORDS_KEY);
    if (raw) {
      try {
        const parsed = JSON.parse(raw);
        if (parsed && Array.isArray(parsed.records)) {
          const cleanedRecords = parsed.records.filter(
            (r) => r["Search Query"] !== "Sample Dataset (Demo)"
          );
          const cleanedBatches = (parsed.batches || []).filter(
            (b) => b.query !== "Sample Dataset (Demo)"
          );
          localData = { records: cleanedRecords, batches: cleanedBatches };
          if (cleanedRecords.length !== parsed.records.length) {
            saveStaticRecords(localData);
          }
        }
      } catch (_e) {
        // Ignore malformed cache
      }
    }

    let remoteData = { records: [], batches: [] };
    try {
      const resp = await fetch("./data/records.json", { cache: "no-store" });
      if (resp.ok) {
        const data = await resp.json();
        remoteData = {
          records: Array.isArray(data.records) ? data.records : [],
          batches: Array.isArray(data.batches) ? data.batches : [],
        };
      }
    } catch (_e) {
      // Offline / file:// fallback
    }

    const seenIds = new Set();
    const mergedRecords = [];
    for (const r of [...remoteData.records, ...localData.records]) {
      const key = r.id || `${r["Business Name"] || ""}::${r["Website"] || ""}`;
      if (seenIds.has(key)) continue;
      seenIds.add(key);
      mergedRecords.push(r);
    }

    const seenBatches = new Set();
    const mergedBatches = [];
    for (const b of [...remoteData.batches, ...localData.batches]) {
      if (!b || !b.id || seenBatches.has(b.id)) continue;
      seenBatches.add(b.id);
      mergedBatches.push(b);
    }

    return { records: mergedRecords, batches: mergedBatches };
  }

  function saveStaticRecords(data) {
    localStorage.setItem(STATIC_RECORDS_KEY, JSON.stringify(data));
  }

  async function getStaticCurrentUser() {
    const uname = localStorage.getItem(STATIC_SESSION_KEY);
    if (!uname) return null;
    const db = await ensureStaticUsers();
    const u = db.users[uname];
    if (!u || u.status !== "active") {
      localStorage.removeItem(STATIC_SESSION_KEY);
      return null;
    }
    return sanitizeUser(u);
  }

  function parseMaxRecords(val) {
    if (val === null || val === undefined || val === "" || String(val).toLowerCase() === "unlimited") {
      return null;
    }
    const n = Number(val);
    if (!Number.isFinite(n) || n <= 0) return null;
    return Math.floor(n);
  }

  function filterStaticRecords(user, allRecords, { search = "", onlySocial = false, onlyContact = false, batchId = "" }) {
    const maxRec = user.max_records != null ? Number(user.max_records) : null;
    const permitted = maxRec != null ? allRecords.slice(0, maxRec) : allRecords;
    let filtered = permitted;
    if (batchId) filtered = filtered.filter((r) => r["Batch ID"] === batchId);
    if (onlySocial) filtered = filtered.filter((r) => Boolean(r["Has Social"]));
    if (onlyContact) {
      filtered = filtered.filter(
        (r) => (r["Phone Number"] && r["Phone Number"] !== "Not Found") || (r["Public Email"] && r["Public Email"] !== "Not Found")
      );
    }
    const q = search.trim().toLowerCase();
    if (q) {
      filtered = filtered.filter((r) =>
        [
          r["Business Name"],
          r["Location"],
          r["Website"],
          r["Phone Number"],
          r["Public Email"],
          r["Search Query"],
        ]
          .map((v) => String(v || "").toLowerCase())
          .join(" ")
          .includes(q)
      );
    }
    return { permitted, filtered, maxRec };
  }

  async function remoteFetch(path, options = {}) {
    const base = window.QuarryConfig.getApiBaseUrl();
    const token = window.QuarryConfig.getToken();
    const headers = new Headers(options.headers || {});
    if (token) headers.set("Authorization", `Bearer ${token}`);
    const res = await fetch(`${base}${path}`, { ...options, headers });
    if (res.status === 401) {
      window.QuarryConfig.setToken("");
      const err = new Error("Authentication required.");
      err.status = 401;
      throw err;
    }
    return res;
  }

  async function remoteJson(path, options = {}) {
    const res = await remoteFetch(path, options);
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      const err = new Error(data.error || `Request failed (${res.status})`);
      err.status = res.status;
      throw err;
    }
    return data;
  }

  return {
    ROLE_DEFAULT_PERMISSIONS,

    isApiMode() {
      return window.QuarryConfig.isApiMode();
    },

    async getPublicAuthConfig() {
      if (this.isApiMode()) {
        try {
          const data = await remoteJson("/api/auth/config");
          return { google_client_id: data.google_client_id || "" };
        } catch (_e) {
          return { google_client_id: "" };
        }
      }
      let remoteCid = "";
      try {
        const resp = await fetch("./data/settings.json", { cache: "no-store" });
        if (resp.ok) {
          const s = await resp.json();
          remoteCid = String(s.google_client_id || "").trim();
        }
      } catch (_e) {
        // Ignore
      }
      const localCid = window.QuarryConfig.getGoogleClientId();
      return { google_client_id: localCid || remoteCid };
    },

    async installStatus() {
      if (this.isApiMode()) {
        try {
          const data = await remoteJson("/api/install/status");
          return { setup_required: Boolean(data.setup_required) };
        } catch (_e) {
          return { setup_required: false };
        }
      }
      return { setup_required: false };
    },

    async installAdmin(payload) {
      if (!this.isApiMode()) {
        throw new Error("First-time setup requires the portal backend.");
      }
      const data = await remoteJson("/api/install", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      window.QuarryConfig.setToken(data.token);
      return data.user;
    },

    async hasSession() {
      if (this.isApiMode()) {
        if (!window.QuarryConfig.getToken()) return false;
        try {
          await this.me();
          return true;
        } catch (_e) {
          return false;
        }
      }
      return Boolean(await getStaticCurrentUser());
    },

    async googleLogin(credential) {
      if (this.isApiMode()) {
        const data = await remoteJson("/api/auth/google", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ credential }),
        });
        window.QuarryConfig.setToken(data.token);
        return data.user;
      }

      const payload = decodeJwtPayload(credential);
      const authCfg = await this.getPublicAuthConfig();
      if (authCfg.google_client_id && payload.aud !== authCfg.google_client_id) {
        throw new Error("Google sign-in configuration mismatch.");
      }
      if (payload.exp && payload.exp * 1000 < Date.now()) {
        throw new Error("Google session expired. Please try again.");
      }
      if (!payload.email_verified || !payload.email) {
        throw new Error("Google email is not verified.");
      }

      const email = String(payload.email).trim().toLowerCase();
      const db = await ensureStaticUsers();
      const matched = Object.values(db.users).find(
        (u) => String(u.email || "").trim().toLowerCase() === email
      );

      if (!matched) {
        throw new Error("You are not added. Please contact an administrator.");
      }
      if (matched.status !== "active") {
        throw new Error("Your account is currently disabled. Contact an administrator.");
      }

      localStorage.setItem(STATIC_SESSION_KEY, matched.username);
      return sanitizeUser(matched);
    },

    async login(username, password) {
      if (this.isApiMode()) {
        const data = await remoteJson("/api/login", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ username, password }),
        });
        window.QuarryConfig.setToken(data.token);
        return data.user;
      }

      const uname = String(username || "").trim().toLowerCase();
      const db = await ensureStaticUsers();
      let user = db.users[uname];
      if (!user && uname.includes("@")) {
        user = Object.values(db.users).find(
          (u) => String(u.email || "").trim().toLowerCase() === uname
        );
      }
      if (!user || !user.password_hash) {
        throw new Error("Invalid credentials or use Google Sign-In.");
      }
      // Static mode: password login is only for admin accounts
      if (user.role !== "admin") {
        throw new Error("Password sign-in is only available for admin. Please use Google Sign-In.");
      }
      const digest = await hashPassword(password, user.salt);
      if (digest !== user.password_hash) throw new Error("Invalid username or password.");
      if (user.status !== "active") throw new Error("Your account is currently disabled.");
      localStorage.setItem(STATIC_SESSION_KEY, user.username);
      return sanitizeUser(user);
    },

    async logout() {
      if (this.isApiMode()) {
        try {
          await remoteFetch("/api/logout", { method: "POST" });
        } catch (_e) {
          // Ignore
        }
        window.QuarryConfig.setToken("");
        return;
      }
      localStorage.removeItem(STATIC_SESSION_KEY);
    },

    async me() {
      if (this.isApiMode()) {
        const data = await remoteJson("/api/me");
        return data.user;
      }
      const user = await getStaticCurrentUser();
      if (!user) {
        const err = new Error("Authentication required.");
        err.status = 401;
        throw err;
      }
      return user;
    },

    async getRecords({ page = 1, search = "", onlySocial = false, onlyContact = false, batchId = "" }) {
      if (this.isApiMode()) {
        const params = new URLSearchParams({
          page: String(page),
          search,
          only_social: String(onlySocial),
          only_contact: String(onlyContact),
          batch_id: batchId,
        });
        return remoteJson(`/api/records?${params.toString()}`);
      }

      const user = await this.me();
      if (!hasPermission(user, "view_records")) {
        throw new Error("You do not have permission to view records.");
      }
      const store = await ensureStaticRecords();
      // Every user — including admins — only sees records they scraped themselves
      const visibleRecords = (store.records || []).filter((r) => r["Scraped By"] === user.username);
      const visibleBatches = (store.batches || []).filter((b) => b.created_by === user.username);
      const { permitted, filtered, maxRec } = filterStaticRecords(user, visibleRecords, {
        search,
        onlySocial,
        onlyContact,
        batchId,
      });

      const perPage = Number(user.per_page || 50);
      const canPaginate = Boolean(user.can_paginate);
      const totalFiltered = filtered.length;

      let currentPage = 1;
      let totalPages = 1;
      let pageItems = [];
      if (!canPaginate) {
        pageItems = filtered.slice(0, perPage);
      } else {
        totalPages = Math.max(1, Math.ceil(totalFiltered / perPage));
        currentPage = Math.max(1, Math.min(Number(page || 1), totalPages));
        const start = (currentPage - 1) * perPage;
        pageItems = filtered.slice(start, start + perPage);
      }

      return {
        user,
        records: pageItems,
        pagination: {
          page: currentPage,
          per_page: perPage,
          total_pages: totalPages,
          total_filtered: totalFiltered,
          total_permitted: permitted.length,
          total_stored: visibleRecords.length,
          max_records: maxRec,
          can_paginate: canPaginate,
          is_capped:
            (maxRec !== null && visibleRecords.length > maxRec) || (!canPaginate && totalFiltered > perPage),
        },
        metrics: {
          permitted_count: permitted.length,
          with_social: permitted.filter((r) => Boolean(r["Has Social"])).length,
          with_phone: permitted.filter((r) => r["Phone Number"] && r["Phone Number"] !== "Not Found").length,
          with_email: permitted.filter((r) => r["Public Email"] && r["Public Email"] !== "Not Found").length,
          total_stored: visibleRecords.length,
        },
        batches: maxRec === null ? visibleBatches : [],
      };
    },

    async exportCsv({ search = "", onlySocial = false, onlyContact = false, batchId = "" }) {
      if (this.isApiMode()) {
        const params = new URLSearchParams({
          search,
          only_social: String(onlySocial),
          only_contact: String(onlyContact),
          batch_id: batchId,
        });
        const res = await remoteFetch(`/api/records/export?${params.toString()}`);
        if (!res.ok) throw new Error("Failed to export CSV.");
        return res.text();
      }

      const user = await this.me();
      if (!hasPermission(user, "export_csv")) {
        throw new Error("You do not have permission to export records.");
      }
      const store = await ensureStaticRecords();
      const visibleRecords = (store.records || []).filter((r) => r["Scraped By"] === user.username);
      let { filtered } = filterStaticRecords(user, visibleRecords, {
        search,
        onlySocial,
        onlyContact,
        batchId,
      });
      if (!user.can_paginate) {
        filtered = filtered.slice(0, Number(user.per_page || 50));
      }

      const cols = [
        "Business Name",
        "Location",
        "Website",
        "Phone Number",
        "Alt Phone",
        "Public Email",
        "Primary Decision-Maker",
        "Role / Responsibility",
        "Personal LinkedIn",
        "Alt Decision-Maker",
        "LinkedIn",
        "Facebook",
        "Instagram",
        "Threads",
        "Search Query",
        "Scraped At",
      ];
      const csvCell = (val) => `"${String(val ?? "").replace(/"/g, '""')}"`;
      const lines = [cols.map(csvCell).join(",")];
      for (const row of filtered) {
        lines.push(cols.map((c) => csvCell(row[c])).join(","));
      }
      return lines.join("\n");
    },

    async startScrape(payload) {
      if (this.isApiMode()) {
        return remoteJson("/api/scrape/start", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
      }

      const me = await this.me();
      if (!hasPermission(me, "run_scraper")) {
        throw new Error("You do not have permission to run searches.");
      }

      if (runnerAvailable()) {
        if (window.QuarryConfig.hasGitHubRunner()) {
          const cfg = window.QuarryConfig.getGitHubConfig();
          const res = await fetch(
            `https://api.github.com/repos/${cfg.repo}/actions/workflows/run-scraper.yml/dispatches`,
            {
              method: "POST",
              headers: {
                Accept: "application/vnd.github+json",
                Authorization: `Bearer ${cfg.token}`,
                "Content-Type": "application/json",
              },
              body: JSON.stringify({
                ref: cfg.branch,
                inputs: {
                  query: String(payload.query || "").trim(),
                  max_leads: String(payload.max_leads || 500),
                  require_social: Boolean(payload.require_social),
                  require_contact: Boolean(payload.require_contact),
                  user: String(me.username || "unknown"),
                },
              }),
            }
          );
          if (!res.ok) {
            const errBody = await res.json().catch(() => ({}));
            throw new Error(errBody.message || `Search trigger failed (HTTP ${res.status}).`);
          }
        } else {
          await proxyCall({
            action: "dispatch",
            inputs: {
              query: String(payload.query || "").trim(),
              max_leads: String(payload.max_leads || 500),
              require_social: Boolean(payload.require_social),
              require_contact: Boolean(payload.require_contact),
              user: String(me.username || "unknown"),
            },
          });
        }
        return { job_id: `gh:${Date.now()}` };
      }

      throw new Error("Search runner is not configured yet. Ask an administrator to configure it in Settings.");
    },

    async scrapeStatus(jobId) {
      if (String(jobId || "").startsWith("gh:")) {
        const startedAt = Number(String(jobId).slice(3)) || Date.now();
        const useProxy = !window.QuarryConfig.hasGitHubRunner() && proxyAvailable();
        const cfg = window.QuarryConfig.getGitHubConfig();
        const headers = {
          Accept: "application/vnd.github+json",
          Authorization: `Bearer ${cfg.token}`,
        };
        let runs = [];
        if (useProxy) {
          const data = await proxyCall({ action: "runs" });
          runs = data.workflow_runs || [];
        } else {
          const res = await fetch(
            `https://api.github.com/repos/${cfg.repo}/actions/workflows/run-scraper.yml/runs?per_page=5`,
            { headers, cache: "no-store" }
          );
          if (!res.ok) {
            throw new Error(`Unable to read search status (HTTP ${res.status}).`);
          }
          runs = (await res.json()).workflow_runs || [];
        }
        const run = runs.find(
          (r) => new Date(r.created_at).getTime() >= startedAt - 20000
        );
        if (!run) {
          return { status: "running", progress: 12, message: "Starting search job..." };
        }
        if (run.status === "queued" || run.status === "waiting" || run.status === "pending") {
          return { status: "running", progress: 22, message: "Search job queued..." };
        }
        if (run.status !== "completed") {
          return { status: "running", progress: 60, message: "Discovering and enriching business leads..." };
        }
        if (run.conclusion !== "success") {
          return { status: "failed", progress: 100, message: `Search failed (${run.conclusion}).` };
        }

        try {
          let fresh = null;
          if (useProxy) {
            const raw = await proxyCall({ action: "file", path: "public/data/records.json" });
            fresh = typeof raw === "string" ? JSON.parse(raw) : raw;
          } else {
            const fileRes = await fetch(
              `https://api.github.com/repos/${cfg.repo}/contents/public/data/records.json?ref=${encodeURIComponent(cfg.branch)}`,
              {
                headers: {
                  Accept: "application/vnd.github.raw+json",
                  Authorization: `Bearer ${cfg.token}`,
                },
                cache: "no-store",
              }
            );
            if (fileRes.ok) fresh = await fileRes.json();
          }
          if (fresh && Array.isArray(fresh.records)) {
            saveStaticRecords({
              records: fresh.records,
              batches: Array.isArray(fresh.batches) ? fresh.batches : [],
            });
          }
        } catch (_e) {
          // Ignore fallback
        }

        return { status: "completed", progress: 100, message: "Search complete! Records updated." };
      }

      return remoteJson(`/api/scrape/status/${encodeURIComponent(jobId)}`);
    },

    async listUsers() {
      if (this.isApiMode()) {
        const data = await remoteJson("/api/admin/users");
        return data.users || [];
      }
      const me = await this.me();
      if (!hasPermission(me, "manage_users")) throw new Error("Access denied.");
      const db = await ensureStaticUsers();
      return Object.values(db.users)
        .map(sanitizeUser)
        .sort((a, b) => (a.role === b.role ? a.username.localeCompare(b.username) : a.role === "admin" ? -1 : 1));
    },

    async createUser(payload) {
      if (this.isApiMode()) {
        const data = await remoteJson("/api/admin/users", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        return data.user;
      }

      const me = await this.me();
      if (!hasPermission(me, "manage_users")) throw new Error("Access denied.");

      const cleanEmail = String(payload.email || "").trim().toLowerCase();
      if (!cleanEmail) {
        throw new Error("Please provide a Google email address.");
      }
      let uname = cleanEmail.split("@")[0].replace(/[^a-z0-9_.-]+/g, "_").replace(/^_+|_+$/g, "").slice(0, 28) || "user";

      const db = await ensureStaticUsers();
      if (
        Object.values(db.users).some((u) => String(u.email || "").trim().toLowerCase() === cleanEmail)
      ) {
        throw new Error(`Email '${cleanEmail}' is already added.`);
      }
      if (db.users[uname]) {
        uname = `${uname.slice(0, 25)}_${randomHex(2)}`;
      }

      const role = ROLE_DEFAULT_PERMISSIONS[payload.role] ? payload.role : "user";
      const now = new Date().toISOString();

      db.users[uname] = {
        username: uname,
        full_name: (payload.full_name || uname).trim().slice(0, 80),
        email: cleanEmail.slice(0, 120),
        auth_provider: "google",
        role,
        status: payload.status === "disabled" ? "disabled" : "active",
        permissions: normalizePermissions(role, payload.permissions),
        max_records: parseMaxRecords(payload.max_records),
        can_paginate: Boolean(payload.can_paginate),
        per_page: Math.max(10, Math.min(200, Number(payload.per_page || 50))),
        created_at: now,
        updated_at: now,
      };
      saveStaticUsers(db);
      const synced = await syncUsersToGitHubIfConfigured(db.users, `add user ${uname}`);
      return { user: sanitizeUser(db.users[uname]), synced };
    },

    async updateUser(username, payload) {
      if (this.isApiMode()) {
        const data = await remoteJson(`/api/admin/users/${encodeURIComponent(username)}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        return { user: data.user, synced: true };
      }

      const me = await this.me();
      if (!hasPermission(me, "manage_users")) throw new Error("Access denied.");
      const uname = String(username || "").trim().toLowerCase();
      const db = await ensureStaticUsers();
      const user = db.users[uname];
      if (!user) throw new Error("User not found.");

      if (payload.full_name !== undefined) user.full_name = String(payload.full_name).trim().slice(0, 80) || uname;
      if (payload.email !== undefined) {
        const newEmail = String(payload.email).trim().toLowerCase().slice(0, 120);
        if (
          newEmail &&
          Object.entries(db.users).some(
            ([k, u]) => k !== uname && String(u.email || "").trim().toLowerCase() === newEmail
          )
        ) {
          throw new Error(`Email '${newEmail}' is already assigned to another user.`);
        }
        user.email = newEmail;
      }
      if (payload.role && ROLE_DEFAULT_PERMISSIONS[payload.role]) {
        if (uname === me.username && payload.role !== "admin") throw new Error("You cannot remove your own admin role.");
        user.role = payload.role;
      }
      if (payload.permissions && typeof payload.permissions === "object") {
        user.permissions = normalizePermissions(user.role, payload.permissions);
      } else if (payload.role) {
        user.permissions = normalizePermissions(user.role);
      }
      if (payload.status === "active" || payload.status === "disabled") {
        if (uname === me.username && payload.status !== "active") throw new Error("You cannot disable your own account.");
        user.status = payload.status;
      }
      if ("max_records" in payload) user.max_records = parseMaxRecords(payload.max_records);
      if ("can_paginate" in payload) user.can_paginate = Boolean(payload.can_paginate);
      if ("per_page" in payload) user.per_page = Math.max(10, Math.min(200, Number(payload.per_page || 50)));
      user.updated_at = new Date().toISOString();
      saveStaticUsers(db);
      const synced = await syncUsersToGitHubIfConfigured(db.users, `update user ${uname}`);
      return { user: sanitizeUser(user), synced };
    },

    async deleteUser(username) {
      if (this.isApiMode()) {
        return remoteJson(`/api/admin/users/${encodeURIComponent(username)}`, { method: "DELETE" });
      }
      const me = await this.me();
      if (!hasPermission(me, "manage_users")) throw new Error("Access denied.");
      const uname = String(username || "").trim().toLowerCase();
      if (uname === me.username) throw new Error("You cannot delete your own active account.");
      const db = await ensureStaticUsers();
      if (!db.users[uname]) throw new Error("User not found.");
      delete db.users[uname];
      saveStaticUsers(db);
      const synced = await syncUsersToGitHubIfConfigured(db.users, `delete user ${uname}`);
      return { ok: true, synced };
    },

    async saveGoogleClientId(clientId) {
      const clean = String(clientId || "").trim();
      window.QuarryConfig.setGoogleClientId(clean);
      if (this.isApiMode()) {
        return remoteJson("/api/admin/settings", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ google_client_id: clean }),
        });
      }
      const synced = await commitJsonToGitHub(
        "public/data/settings.json",
        { google_client_id: clean },
        "chore: update Google OAuth client ID"
      ).catch(() => false);
      return { ok: true, synced };
    },

    async clearRecords() {
      if (this.isApiMode()) {
        return remoteJson("/api/admin/records/clear", { method: "POST" });
      }
      const meUser = await this.me();
      const store = await ensureStaticRecords();
      // Every user can only clear their own records
      const remaining = (store.records || []).filter((r) => r["Scraped By"] !== meUser.username);
      const remainingBatches = (store.batches || []).filter((b) => b.created_by !== meUser.username);
      const clearedStore = { records: remaining, batches: remainingBatches };
      saveStaticRecords(clearedStore);
      // Also clear the shared records.json on GitHub so remote records don't merge back
      let synced = false;
      if (runnerAvailable()) {
        try {
          await commitJsonToGitHub(
            "public/data/records.json",
            clearedStore,
            `chore: clear records for '${meUser.username}'`
          );
          synced = true;
        } catch (_e) {
          // Keep local clear even if remote sync fails
        }
      }
      return { ok: true, synced };
    },

    async getStorageStats() {
      if (this.isApiMode()) {
        return remoteJson("/api/admin/storage");
      }
      const db = await ensureStaticUsers();
      const store = await ensureStaticRecords();
      return {
        user_count: Object.keys(db.users || {}).length,
        record_count: (store.records || []).length,
      };
    },

    async getSettings() {
      if (this.isApiMode()) {
        return remoteJson("/api/admin/settings");
      }
      const authCfg = await this.getPublicAuthConfig();
      return {
        google_client_id: authCfg.google_client_id || "",
        gsheet_webhook: "",
        google_maps_api_key_set: false,
      };
    },

    async saveSettings(payload) {
      if (!this.isApiMode()) {
        throw new Error("Connect a backend service URL to save webhook integrations.");
      }
      return remoteJson("/api/admin/settings", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
    },

    async exportUsersJson() {
      if (this.isApiMode()) {
        const users = await this.listUsers();
        return JSON.stringify({ users }, null, 2);
      }
      const db = await ensureStaticUsers();
      return JSON.stringify(buildPublicUsersDirectory(db.users), null, 2);
    },

    async importUsersJson(text) {
      if (this.isApiMode()) {
        throw new Error("User import is not supported with the portal backend. Add users from the Users tab.");
      }
      const parsed = JSON.parse(text);
      if (!parsed || typeof parsed.users !== "object" || Array.isArray(parsed.users)) {
        throw new Error("Invalid users file format.");
      }
      const db = await ensureStaticUsers();
      const merged = { ...db.users, ...parsed.users };
      saveStaticUsers({ users: merged });
      await syncUsersToGitHubIfConfigured(merged, "import users list");
      return Object.keys(parsed.users).length;
    },

    async exportRecordsJson() {
      if (this.isApiMode()) {
        const res = await this.getRecords({ page: 1 });
        return JSON.stringify({ records: res.records || [] }, null, 2);
      }
      const store = await ensureStaticRecords();
      return JSON.stringify(store, null, 2);
    },

    async importRecordsJson(text) {
      if (this.isApiMode()) {
        throw new Error("Record import is not supported with the portal backend.");
      }
      const parsed = JSON.parse(text);
      const list = Array.isArray(parsed) ? parsed : parsed.records;
      if (!Array.isArray(list)) {
        throw new Error("Invalid records file format.");
      }
      let existingLocal = { records: [], batches: [] };
      try {
        const raw = localStorage.getItem(STATIC_RECORDS_KEY);
        if (raw) existingLocal = JSON.parse(raw) || existingLocal;
      } catch (_e) {
        // Ignore
      }
      existingLocal.records = [...list, ...(existingLocal.records || [])];
      if (Array.isArray(parsed.batches)) {
        existingLocal.batches = [...parsed.batches, ...(existingLocal.batches || [])];
      }
      saveStaticRecords(existingLocal);
      return list.length;
    },
  };
})();
