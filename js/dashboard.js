document.addEventListener("DOMContentLoaded", () => {
  const state = {
    user: null,
    page: 1,
    search: "",
    onlySocial: false,
    onlyContact: false,
    batchId: "",
    usersCache: [],
    pollTimer: null,
  };

  const PERM_CHECKBOXES = {
    view_records: "perm-view-records",
    run_scraper: "perm-run-scraper",
    export_csv: "perm-export-csv",
    show_metrics: "perm-show-metrics",
    show_access_pill: "perm-show-access-pill",
    manage_users: "perm-manage-users",
    manage_settings: "perm-manage-settings",
  };

  const PERM_LABELS = {
    view_records: "Records",
    run_scraper: "Search",
    export_csv: "CSV",
    show_metrics: "Metrics",
    show_access_pill: "Quota Pill",
    manage_users: "Users",
    manage_settings: "Settings",
  };

  function escapeHtml(val) {
    return String(val ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function safeUrl(raw) {
    const val = String(raw || "").trim();
    if (/^https?:\/\//i.test(val)) return val;
    return "";
  }

  function can(permKey) {
    if (!state.user) return false;
    if (state.user.role === "admin") return true;
    return Boolean(state.user.permissions && state.user.permissions[permKey]);
  }

  function showToast(msg, type = "success") {
    const el = document.getElementById("global-toast");
    el.textContent = msg;
    el.className = `toast ${type}`;
    clearTimeout(el._timer);
    el._timer = setTimeout(() => {
      el.className = "toast hidden";
    }, 4500);
  }

  function downloadFile(filename, content, mimeType) {
    const blob = new Blob([content], { type: mimeType });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  }

  function handleError(err) {
    if (err && err.status === 401) {
      window.location.href = "./index.html";
      return;
    }
    showToast(err.message || "Operation failed.", "error");
  }

  async function init() {
    try {
      state.user = await window.QuarryAPI.me();
      applyPermissionsUI(state.user);

      if (can("view_records")) {
        await loadRecords(1);
      } else {
        switchToFirstAllowedView();
      }
      if (can("manage_users")) loadAdminUsers();
      if (can("manage_settings")) loadStorageAndSettings();
      resumeActiveJob();
    } catch (err) {
      if (err && err.status === 401) {
        window.location.href = "./index.html";
      } else {
        handleError(err);
      }
    }
  }

  function applyPermissionsUI(user) {
    document.getElementById("sidebar-username").textContent = user.full_name || user.username;
    document.getElementById("user-avatar").textContent = (user.full_name || user.username || "U")[0].toUpperCase();
    document.getElementById("sidebar-role").textContent = user.role;

    const showQuota = can("show_access_pill");
    const limitLabel = user.max_records == null ? "Unlimited" : `${user.max_records} max`;
    const quotaEl = document.getElementById("sidebar-quota");
    quotaEl.textContent = showQuota ? limitLabel : "";

    const pill = document.getElementById("access-pill");
    const pillText = document.getElementById("access-pill-text");
    const pageText = user.can_paginate ? `${user.per_page}/page` : "Page 1 Only";
    pillText.textContent = `Access: ${limitLabel} • ${pageText}`;
    pill.classList.toggle("restricted", user.max_records != null || !user.can_paginate);
    pill.classList.toggle("hidden", !showQuota);

    // Sidebar navigation permissions
    document.querySelectorAll(".nav-item[data-perm]").forEach((btn) => {
      btn.classList.toggle("hidden", !can(btn.dataset.perm));
    });

    // Feature panel permissions inside Records view
    document.getElementById("runner-panel").classList.toggle("hidden", !can("run_scraper"));
    document.getElementById("metrics-grid").classList.toggle("hidden", !can("show_metrics"));
    document.getElementById("export-csv-btn").classList.toggle("hidden", !can("export_csv"));
    document.getElementById("clear-records-page-btn").classList.toggle("hidden", !can("export_csv"));
  }

  function switchToFirstAllowedView() {
    const firstAllowed = [...document.querySelectorAll(".nav-item[data-perm]")].find(
      (btn) => !btn.classList.contains("hidden")
    );
    if (firstAllowed) {
      firstAllowed.click();
    } else {
      document.getElementById("records-tbody").innerHTML =
        `<tr><td colspan="9" class="empty-cell">No dashboard sections are enabled for your account. Contact an administrator.</td></tr>`;
    }
  }

  function userAccessSignature(u) {
    return JSON.stringify({
      role: u.role,
      status: u.status,
      permissions: u.permissions,
      max_records: u.max_records,
      can_paginate: u.can_paginate,
      per_page: u.per_page,
    });
  }

  async function refreshUser() {
    try {
      const fresh = await window.QuarryAPI.me();
      const changed = state.user && userAccessSignature(state.user) !== userAccessSignature(fresh);
      state.user = fresh;
      applyPermissionsUI(fresh);

      const activeBtn = document.querySelector(".nav-item.active");
      if (activeBtn && activeBtn.dataset.perm && !can(activeBtn.dataset.perm)) {
        switchToFirstAllowedView();
      }
      if (changed) {
        showToast("Your account permissions were updated.", "info");
        if (can("view_records")) loadRecords(state.page);
      }
    } catch (err) {
      if (err && err.status === 401) {
        window.location.href = "./index.html";
      }
    }
  }

  const viewTitles = {
    records: ["Lead Records", "Search, filter, and export verified business records"],
    users: ["User Management", "Manage team members, roles, permissions, and record limits"],
    storage: ["Settings", "Configure Google Sign-In and manage stored records"],
  };

  document.querySelectorAll(".nav-item").forEach((btn) => {
    btn.addEventListener("click", () => {
      const view = btn.dataset.view;
      if (btn.dataset.perm && !can(btn.dataset.perm)) return;

      document.querySelectorAll(".nav-item").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      document.querySelectorAll(".view-section").forEach((sec) => sec.classList.remove("active"));
      document.getElementById(`view-${view}`).classList.add("active");

      const [title, sub] = viewTitles[view] || viewTitles.records;
      document.getElementById("page-heading").textContent = title;
      document.getElementById("page-subheading").textContent = sub;

      document.getElementById("sidebar").classList.remove("open");
      if (view === "users") loadAdminUsers();
      if (view === "storage") loadStorageAndSettings();
    });
  });

  document.getElementById("mobile-menu-btn").addEventListener("click", () => {
    document.getElementById("sidebar").classList.toggle("open");
  });

  document.getElementById("logout-btn").addEventListener("click", async () => {
    await window.QuarryAPI.logout();
    window.location.href = "./index.html";
  });

  // ==========================================
  // RECORDS EXPLORER & PAGINATION (50 / PAGE)
  // ==========================================
  async function loadRecords(page = state.page) {
    if (!can("view_records")) return;
    state.page = page;
    try {
      const data = await window.QuarryAPI.getRecords({
        page,
        search: state.search,
        onlySocial: state.onlySocial,
        onlyContact: state.onlyContact,
        batchId: state.batchId,
      });
      if (data.user) {
        state.user = data.user;
        applyPermissionsUI(data.user);
      }
      renderMetrics(data.metrics);
      renderCapBanner(data.pagination);
      renderBatchFilter(data.batches || []);
      renderRecordsTable(data.records || [], data.pagination);
      renderPagination(data.pagination);
    } catch (err) {
      handleError(err);
    }
  }

  function renderMetrics(metrics) {
    document.getElementById("metric-permitted").textContent = (metrics.permitted_count || 0).toLocaleString();
    document.getElementById("metric-social").textContent = (metrics.with_social || 0).toLocaleString();
    document.getElementById("metric-phone").textContent = (metrics.with_phone || 0).toLocaleString();
    document.getElementById("metric-email").textContent = (metrics.with_email || 0).toLocaleString();
    document.getElementById("metric-stored").textContent = (metrics.total_stored || 0).toLocaleString();
  }

  function renderCapBanner(pg) {
    const banner = document.getElementById("cap-banner");
    const title = document.getElementById("cap-banner-title");
    const text = document.getElementById("cap-banner-text");

    if (can("show_access_pill") && (pg.max_records != null || !pg.can_paginate)) {
      banner.classList.remove("hidden");
      const capPart = pg.max_records != null
        ? `Your account can view up to ${pg.max_records.toLocaleString()} records`
        : "Your account has unlimited record access";
      const pagePart = pg.can_paginate
        ? `(${pg.per_page} per page).`
        : `(Page 1 only, up to ${pg.per_page} records).`;
      title.textContent = "Account Access Policy";
      text.textContent = `${capPart} ${pagePart}`;
    } else {
      banner.classList.add("hidden");
    }
  }

  function renderBatchFilter(batches) {
    const sel = document.getElementById("records-batch-filter");
    if (!batches.length) {
      sel.classList.add("hidden");
      return;
    }
    sel.classList.remove("hidden");
    const current = state.batchId;
    sel.innerHTML = `<option value="">All Searches</option>` +
      batches
        .map((b) => `<option value="${escapeHtml(b.id)}">${escapeHtml(b.query)} (${b.count})</option>`)
        .join("");
    sel.value = current;
  }

  function renderRecordsTable(records, pg) {
    const tbody = document.getElementById("records-tbody");
    if (!records.length) {
      tbody.innerHTML = `<tr><td colspan="9" class="empty-cell">No records available yet.</td></tr>`;
      return;
    }

    const offset = (pg.page - 1) * pg.per_page;
    tbody.innerHTML = records
      .map((r, idx) => {
        const siteUrl = safeUrl(r["Website"]);
        const siteHtml = siteUrl
          ? `<a class="table-link" href="${escapeHtml(siteUrl)}" target="_blank" rel="noopener noreferrer">${escapeHtml(siteUrl.replace(/^https?:\/\/(www\.)?/i, ""))}</a>`
          : `<span class="sub-text">${escapeHtml(r["Website"] || "Not Listed")}</span>`;

        const socials = [
          ["LinkedIn", r["LinkedIn"]],
          ["Facebook", r["Facebook"]],
          ["Instagram", r["Instagram"]],
          ["Threads", r["Threads"]],
        ]
          .filter(([, url]) => safeUrl(url))
          .map(
            ([label, url]) =>
              `<a class="social-chip" href="${escapeHtml(safeUrl(url))}" target="_blank" rel="noopener noreferrer">${label}</a>`
          )
          .join("");

        const altPhone = r["Alt Phone"] && r["Alt Phone"] !== "None"
          ? `<span class="sub-text">Alt: ${escapeHtml(r["Alt Phone"])}</span>`
          : "";

        const dmName = r["Primary Decision-Maker"];
        const dmRole = r["Role / Responsibility"];
        const dmLi = safeUrl(r["Personal LinkedIn"]);
        const dmHtml = dmName && dmName !== "Not Listed"
          ? `<span class="biz-name">${escapeHtml(dmName)}</span>${dmRole && dmRole !== "Not Listed" ? `<span class="sub-text">${escapeHtml(dmRole)}</span>` : ""}${dmLi ? `<a class="social-chip" href="${escapeHtml(dmLi)}" target="_blank" rel="noopener noreferrer">LI</a>` : ""}`
          : `<span class="sub-text">—</span>`;

        return `
          <tr>
            <td class="col-idx">${offset + idx + 1}</td>
            <td><span class="biz-name">${escapeHtml(r["Business Name"])}</span></td>
            <td>${escapeHtml(r["Location"] || "—")}</td>
            <td>${siteHtml}</td>
            <td>${escapeHtml(r["Phone Number"] || "Not Found")}${altPhone}</td>
            <td>${escapeHtml(r["Public Email"] || "Not Found")}</td>
            <td>${dmHtml}</td>
            <td><div class="social-badges">${socials || '<span class="sub-text">None</span>'}</div></td>
            <td><span class="sub-text">${escapeHtml(r["Search Query"] || "—")}</span></td>
          </tr>
        `;
      })
      .join("");
  }

  function renderPagination(pg) {
    const summary = document.getElementById("pagination-summary");
    const controls = document.getElementById("pagination-controls");

    if (pg.total_filtered === 0) {
      summary.textContent = "Showing 0 of 0 records";
      controls.innerHTML = "";
      return;
    }

    const start = (pg.page - 1) * pg.per_page + 1;
    const visibleEnd = pg.can_paginate
      ? Math.min(pg.page * pg.per_page, pg.total_filtered)
      : Math.min(pg.per_page, pg.total_filtered);

    summary.textContent = `Showing ${start}–${visibleEnd} of ${pg.total_filtered.toLocaleString()} records (Page ${pg.page} of ${pg.total_pages})`;

    if (!pg.can_paginate) {
      controls.innerHTML = `
        <button class="page-btn" type="button" disabled>Prev</button>
        <button class="page-btn active" type="button">1</button>
        <button class="page-btn" type="button" disabled>Next</button>
      `;
      return;
    }

    const buttons = [];
    buttons.push(
      `<button class="page-btn" type="button" data-page="${pg.page - 1}" ${pg.page <= 1 ? "disabled" : ""}>Prev</button>`
    );

    const totalPages = pg.total_pages;
    const pages = new Set([1, totalPages, pg.page - 1, pg.page, pg.page + 1]);
    const sorted = [...pages].filter((p) => p >= 1 && p <= totalPages).sort((a, b) => a - b);

    let last = 0;
    for (const p of sorted) {
      if (p - last > 1) {
        buttons.push(`<span class="sub-text" style="padding:0 4px;">…</span>`);
      }
      buttons.push(
        `<button class="page-btn ${p === pg.page ? "active" : ""}" type="button" data-page="${p}">${p}</button>`
      );
      last = p;
    }

    buttons.push(
      `<button class="page-btn" type="button" data-page="${pg.page + 1}" ${pg.page >= totalPages ? "disabled" : ""}>Next</button>`
    );

    controls.innerHTML = buttons.join("");
    controls.querySelectorAll("button[data-page]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const targetPage = Number(btn.dataset.page);
        if (targetPage >= 1 && targetPage <= totalPages && targetPage !== pg.page) {
          loadRecords(targetPage);
        }
      });
    });
  }

  let searchTimer = null;
  document.getElementById("records-search").addEventListener("input", (e) => {
    state.search = e.target.value;
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => loadRecords(1), 250);
  });

  document.getElementById("filter-social").addEventListener("change", (e) => {
    state.onlySocial = e.target.checked;
    loadRecords(1);
  });

  document.getElementById("filter-contact").addEventListener("change", (e) => {
    state.onlyContact = e.target.checked;
    loadRecords(1);
  });

  document.getElementById("records-batch-filter").addEventListener("change", (e) => {
    state.batchId = e.target.value;
    loadRecords(1);
  });

  document.getElementById("export-csv-btn").addEventListener("click", async () => {
    try {
      const csv = await window.QuarryAPI.exportCsv({
        search: state.search,
        onlySocial: state.onlySocial,
        onlyContact: state.onlyContact,
        batchId: state.batchId,
      });
      downloadFile("quarry_records.csv", csv, "text/csv;charset=utf-8");
    } catch (err) {
      handleError(err);
    }
  });

  // ==========================================
  // LEAD DISCOVERY RUNNER
  // ==========================================
  // Business taxonomy picker — fills the query with a curated niche
  let nichesData = null;
  async function loadNiches() {
    if (nichesData) return nichesData;
    try {
      const res = await fetch("./data/niches.json", { cache: "no-store" });
      if (res.ok) nichesData = await res.json();
    } catch (_e) {
      // Taxonomy is optional — free-text query still works
    }
    return nichesData;
  }

  const industrySel = document.getElementById("scrape-industry");
  const nicheSel = document.getElementById("scrape-niche");
  const queryInput = document.getElementById("scrape-query");

  async function populateNiches() {
    const data = await loadNiches();
    if (!data || !industrySel || !nicheSel) return;
    for (const cat of data.categories || []) {
      const opt = document.createElement("option");
      opt.value = cat.id;
      opt.textContent = cat.name;
      industrySel.appendChild(opt);
    }
  }

  if (industrySel && nicheSel) {
    populateNiches();
    industrySel.addEventListener("change", () => {
      nicheSel.innerHTML = `<option value="">Select sub-category…</option>`;
      const cat = (nichesData?.categories || []).find((c) => c.id === industrySel.value);
      for (const n of cat?.niches || []) {
        const opt = document.createElement("option");
        opt.value = n.name;
        opt.textContent = `${n.name}${n.naics ? ` (NAICS ${n.naics})` : ""}`;
        nicheSel.appendChild(opt);
      }
    });
    nicheSel.addEventListener("change", () => {
      if (!nicheSel.value || !queryInput) return;
      queryInput.value = nicheSel.value;
      const cityInput = document.getElementById("scrape-city");
      (cityInput || queryInput).focus();
    });
  }

  // Persist the active scrape job so a page refresh doesn't lose tracking —
  // the GitHub job keeps running server-side regardless.
  const ACTIVE_JOB_KEY = "quarry_active_job";
  function saveActiveJob(jobId, query) {
    try {
      localStorage.setItem(ACTIVE_JOB_KEY, JSON.stringify({ job_id: jobId, query: query || "", ts: Date.now() }));
    } catch (_e) { /* ignore */ }
  }
  function loadActiveJob() {
    try {
      return JSON.parse(localStorage.getItem(ACTIVE_JOB_KEY) || "null");
    } catch (_e) {
      return null;
    }
  }
  function clearActiveJob() {
    try { localStorage.removeItem(ACTIVE_JOB_KEY); } catch (_e) { /* ignore */ }
  }

  function trackJob(jobId) {
    const btn = document.getElementById("scrape-submit-btn");
    const box = document.getElementById("scrape-progress-box");
    const fill = document.getElementById("scrape-progress-fill");
    const statusText = document.getElementById("scrape-status-text");
    const pctText = document.getElementById("scrape-percent-text");
    btn.disabled = true;
    btn.textContent = "Searching...";
    box.classList.remove("hidden");
    clearInterval(state.pollTimer);
    state.pollTimer = setInterval(async () => {
      try {
        const job = await window.QuarryAPI.scrapeStatus(jobId);
        const pct = Math.min(100, Math.max(0, job.progress || 0));
        fill.style.width = `${pct}%`;
        pctText.textContent = `${pct}%`;
        statusText.textContent = job.message || "Searching...";

        if (job.status === "completed" || job.status === "failed") {
          clearInterval(state.pollTimer);
          clearActiveJob();
          btn.disabled = false;
          btn.textContent = "Search";
          if (job.status === "completed") {
            showToast(job.message || "Search complete!", "success");
            await loadRecords(1);
          } else {
            showToast(job.message || "Search failed.", "error");
          }
        }
      } catch (pollErr) {
        if (pollErr && pollErr.status === 404) {
          clearInterval(state.pollTimer);
          clearActiveJob();
          btn.disabled = false;
          btn.textContent = "Search";
          box.classList.add("hidden");
          return;
        }
        clearInterval(state.pollTimer);
        btn.disabled = false;
        btn.textContent = "Search";
        handleError(pollErr);
      }
    }, 3000);
  }

  function resumeActiveJob() {
    const saved = loadActiveJob();
    if (!saved || !saved.job_id || !can("run_scraper")) return;
    const q = saved.query ? ` — "${saved.query}"` : "";
    document.getElementById("scrape-status-text").textContent = `Resuming search${q}...`;
    trackJob(saved.job_id);
  }

  document.getElementById("scrape-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const category = document.getElementById("scrape-query").value.trim();
    const city = (document.getElementById("scrape-city")?.value || "").trim();
    if (!category && !city) return;
    let query = category;
    if (city) {
      if (/\bin\s*$/i.test(category)) {
        // "roofing contractors in" + city -> "roofing contractors in Texas"
        query = `${category} ${city}`;
      } else if (!/\bin\b/i.test(category)) {
        // no location yet -> append "in <city>"
        query = category ? `${category} in ${city}` : city;
      }
      // else: category already contains "in <place>" -> it wins, city ignored
    }

    // No lead limit — scraper enriches every discovered candidate.
    const max_leads = 0;
    const require_social = document.getElementById("scrape-require-social").checked;
    const require_contact = document.getElementById("scrape-require-contact").checked;

    const box = document.getElementById("scrape-progress-box");
    const fill = document.getElementById("scrape-progress-fill");
    const statusText = document.getElementById("scrape-status-text");
    const pctText = document.getElementById("scrape-percent-text");

    box.classList.remove("hidden");
    fill.style.width = "4%";
    pctText.textContent = "4%";
    statusText.textContent = `Searching for "${query}"...`;

    try {
      const startRes = await window.QuarryAPI.startScrape({
        query,
        max_leads,
        require_social,
        require_contact,
      });
      saveActiveJob(startRes.job_id, query);
      trackJob(startRes.job_id);
    } catch (err) {
      const btn = document.getElementById("scrape-submit-btn");
      btn.disabled = false;
      btn.textContent = "Search";
      box.classList.add("hidden");
      handleError(err);
    }
  });

  // ==========================================
  // USER MANAGEMENT (ROLES & PERMISSIONS)
  // ==========================================
  async function loadAdminUsers() {
    if (!can("manage_users")) return;
    try {
      state.usersCache = await window.QuarryAPI.listUsers();
      renderUsersTable(state.usersCache);
    } catch (err) {
      handleError(err);
    }
  }

  function renderUsersTable(users) {
    const tbody = document.getElementById("users-tbody");
    if (!users.length) {
      tbody.innerHTML = `<tr><td colspan="8" class="empty-cell">No users added yet.</td></tr>`;
      return;
    }

    tbody.innerHTML = users
      .map((u) => {
        const maxLabel = u.max_records == null ? "Unlimited" : `${Number(u.max_records).toLocaleString()} max`;
        const pageBadge = u.can_paginate
          ? `<span class="badge badge-success">Allowed (${u.per_page || 50}/p)</span>`
          : `<span class="badge badge-warn">Page 1 Only</span>`;
        const statusBadge = u.status === "active"
          ? `<span class="badge badge-success">Active</span>`
          : `<span class="badge badge-danger">Disabled</span>`;
        const roleBadge = u.role === "admin"
          ? `<span class="badge badge-admin">Admin</span>`
          : `<span class="badge badge-user">${escapeHtml(u.role)}</span>`;
        const isSelf = state.user && u.username === state.user.username;

        const perms = u.permissions || {};
        const permTags = Object.entries(PERM_LABELS)
          .filter(([k]) => perms[k])
          .map(([, label]) => `<span class="perm-tag">${label}</span>`)
          .join("");

        return `
          <tr>
            <td><strong>${escapeHtml(u.full_name || u.username)}</strong><span class="sub-text">@${escapeHtml(u.username)}</span></td>
            <td>${escapeHtml(u.email || "—")}</td>
            <td>${roleBadge}</td>
            <td>${statusBadge}</td>
            <td class="mono">${escapeHtml(maxLabel)}</td>
            <td>${pageBadge}</td>
            <td><div class="perm-tags">${permTags || '<span class="sub-text">None</span>'}</div></td>
            <td class="text-right">
              <div class="row-actions">
                <button class="btn btn-secondary btn-sm edit-user-btn" data-username="${escapeHtml(u.username)}" type="button">
                  Manage
                </button>
                <button class="btn btn-danger btn-sm delete-user-btn" data-username="${escapeHtml(u.username)}" type="button" ${isSelf ? "disabled" : ""}>
                  Delete
                </button>
              </div>
            </td>
          </tr>
        `;
      })
      .join("");

    tbody.querySelectorAll(".edit-user-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const target = state.usersCache.find((x) => x.username === btn.dataset.username);
        if (target) openUserModal("edit", target);
      });
    });

    tbody.querySelectorAll(".delete-user-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const uname = btn.dataset.username;
        if (!confirm(`Delete user "${uname}"?`)) return;
        try {
          await window.QuarryAPI.deleteUser(uname);
          showToast(`Removed user '${uname}'.`);
          loadAdminUsers();
        } catch (err) {
          handleError(err);
        }
      });
    });
  }

  const modal = document.getElementById("user-modal");
  const modalAlert = document.getElementById("user-modal-alert");
  let editingUsername = "";

  function applyRolePresetToModal(role, existingPerms = null) {
    const defaults = window.QuarryAPI.ROLE_DEFAULT_PERMISSIONS[role] || window.QuarryAPI.ROLE_DEFAULT_PERMISSIONS.user;
    const perms = existingPerms || defaults;
    for (const [key, id] of Object.entries(PERM_CHECKBOXES)) {
      const el = document.getElementById(id);
      if (el) {
        el.checked = role === "admin" ? true : Boolean(perms[key]);
        el.disabled = role === "admin";
      }
    }
  }

  function collectModalPermissions() {
    const perms = {};
    for (const [key, id] of Object.entries(PERM_CHECKBOXES)) {
      const el = document.getElementById(id);
      perms[key] = Boolean(el && el.checked);
    }
    return perms;
  }

  document.getElementById("um-role").addEventListener("change", (e) => {
    applyRolePresetToModal(e.target.value);
  });

  function openUserModal(mode, user = null) {
    modalAlert.className = "alert hidden";
    document.getElementById("um-mode").value = mode;

    if (mode === "create") {
      editingUsername = "";
      document.getElementById("user-modal-title").textContent = "Add User";
      document.getElementById("um-fullname").value = "";
      document.getElementById("um-email").value = "";
      document.getElementById("um-role").value = "user";
      document.getElementById("um-status").value = "active";
      document.getElementById("um-max-records").value = "50";
      document.getElementById("um-per-page").value = "50";
      document.getElementById("um-can-paginate").checked = false;
      applyRolePresetToModal("user");
    } else {
      editingUsername = user.username;
      document.getElementById("user-modal-title").textContent = `Manage Access: ${user.full_name || user.username}`;
      document.getElementById("um-fullname").value = user.full_name || "";
      document.getElementById("um-email").value = user.email || "";
      document.getElementById("um-role").value = user.role || "user";
      document.getElementById("um-status").value = user.status || "active";
      document.getElementById("um-max-records").value = user.max_records == null ? "" : String(user.max_records);
      document.getElementById("um-per-page").value = String(user.per_page || 50);
      document.getElementById("um-can-paginate").checked = Boolean(user.can_paginate);
      applyRolePresetToModal(user.role || "user", user.permissions);
    }

    modal.classList.remove("hidden");
  }

  function closeUserModal() {
    modal.classList.add("hidden");
  }

  document.getElementById("open-create-user-btn").addEventListener("click", () => openUserModal("create"));
  document.getElementById("close-user-modal").addEventListener("click", closeUserModal);
  document.getElementById("cancel-user-modal").addEventListener("click", closeUserModal);
  modal.addEventListener("click", (e) => {
    if (e.target === modal) closeUserModal();
  });

  document.querySelectorAll(".preset-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const limit = btn.dataset.limit;
      document.getElementById("um-max-records").value = limit;
      if (limit === "" || Number(limit) > 50) {
        document.getElementById("um-can-paginate").checked = true;
      }
    });
  });

  document.getElementById("user-modal-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    modalAlert.className = "alert hidden";

    const mode = document.getElementById("um-mode").value;
    const maxRaw = document.getElementById("um-max-records").value.trim();
    const payload = {
      full_name: document.getElementById("um-fullname").value.trim(),
      email: document.getElementById("um-email").value.trim(),
      role: document.getElementById("um-role").value,
      status: document.getElementById("um-status").value,
      permissions: collectModalPermissions(),
      max_records: maxRaw === "" ? null : Number(maxRaw),
      per_page: Number(document.getElementById("um-per-page").value || 50),
      can_paginate: document.getElementById("um-can-paginate").checked,
    };

    try {
      if (mode === "create") {
        const res = await window.QuarryAPI.createUser(payload);
        showToast(
          res.synced
            ? `Added '${payload.email}' and synced user directory.`
            : `Added '${payload.email}'.`
        );
      } else {
        const res = await window.QuarryAPI.updateUser(editingUsername, payload);
        showToast(res.synced ? `Updated '${editingUsername}' and synced.` : `Updated '${editingUsername}'.`);
        if (state.user && editingUsername === state.user.username) {
          state.user = res.user;
          applyPermissionsUI(state.user);
          if (can("view_records")) await loadRecords(1);
        }
      }
      closeUserModal();
      loadAdminUsers();
    } catch (err) {
      modalAlert.textContent = err.message;
      modalAlert.className = "alert alert-error";
    }
  });

  document.getElementById("export-users-json-btn").addEventListener("click", async () => {
    try {
      const jsonText = await window.QuarryAPI.exportUsersJson();
      downloadFile("users.json", jsonText, "application/json");
    } catch (err) {
      handleError(err);
    }
  });

  document.getElementById("import-users-json-input").addEventListener("change", async (e) => {
    const file = e.target.files[0];
    if (!file) return;
    try {
      const text = await file.text();
      const count = await window.QuarryAPI.importUsersJson(text);
      showToast(`Imported ${count} users.`);
      loadAdminUsers();
    } catch (err) {
      handleError(err);
    } finally {
      e.target.value = "";
    }
  });

  // ==========================================
  // SETTINGS
  // ==========================================
  async function loadStorageAndSettings() {
    if (!can("manage_settings")) return;
    const tokenInput = document.getElementById("cfg-gh-token");
    try {
      const [stats, settings] = await Promise.all([
        window.QuarryAPI.getStorageStats(),
        window.QuarryAPI.getSettings(),
      ]);
      document.getElementById("stat-user-count").textContent = stats.user_count;
      document.getElementById("stat-record-count").textContent = stats.record_count;
      document.getElementById("cfg-google-client-id").value = settings.google_client_id || "";
      const ingestInput = document.getElementById("cfg-ingest-secret");
      if (ingestInput) ingestInput.value = settings.ingest_secret || "";
      const apiUrlInput = document.getElementById("cfg-api-url");
      if (apiUrlInput) apiUrlInput.value = window.location.origin;
      if (tokenInput) {
        const tokenSet = window.QuarryAPI.isApiMode()
          ? Boolean(settings.github_token_set)
          : Boolean(window.QuarryConfig.getGitHubConfig().token);
        tokenInput.value = "";
        tokenInput.placeholder = tokenSet ? "•••••••• (token saved on server)" : "Paste personal access token";
      }
    } catch (_err) {
      // Ignore
    }
  }

  document.getElementById("oauth-config-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const clientId = document.getElementById("cfg-google-client-id").value.trim();
    try {
      const res = await window.QuarryAPI.saveGoogleClientId(clientId);
      showToast(
        res.synced
          ? "Saved Google OAuth Client ID and synced settings."
          : "Saved Google OAuth Client ID."
      );
    } catch (err) {
      handleError(err);
    }
  });

  document.getElementById("import-records-json-input").addEventListener("change", async (e) => {
    const file = e.target.files[0];
    if (!file) return;
    try {
      const text = await file.text();
      const count = await window.QuarryAPI.importRecordsJson(text);
      showToast(`Imported ${count} records.`);
      await loadRecords(1);
      loadStorageAndSettings();
    } catch (err) {
      handleError(err);
    } finally {
      e.target.value = "";
    }
  });

  document.getElementById("export-records-json-btn").addEventListener("click", async () => {
    try {
      const jsonText = await window.QuarryAPI.exportRecordsJson();
      downloadFile("records.json", jsonText, "application/json");
    } catch (err) {
      handleError(err);
    }
  });

  async function handleClearRecords() {
    if (!confirm("Clear ALL stored records? This cannot be undone.")) return;
    try {
      const res = await window.QuarryAPI.clearRecords();
      showToast(
        res && res.synced === false
          ? "Cleared local records. Remote sync unavailable — records may reappear after refresh."
          : "Cleared all records."
      );
      await loadRecords(1);
      loadStorageAndSettings();
    } catch (err) {
      handleError(err);
    }
  }

  document.getElementById("clear-records-btn").addEventListener("click", handleClearRecords);
  document.getElementById("clear-records-page-btn").addEventListener("click", handleClearRecords);

  document.getElementById("gh-config-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const tokenInput = document.getElementById("cfg-gh-token").value.trim();
    try {
      if (window.QuarryAPI.isApiMode()) {
        if (!tokenInput) {
          showToast("Paste a GitHub token first, then save.");
          return;
        }
        await window.QuarryAPI.saveSettings({ github_token: tokenInput });
        document.getElementById("cfg-gh-token").value = "";
        showToast("Saved search runner token on server.");
      } else {
        const updates = {};
        if (tokenInput && tokenInput !== "••••••••") {
          updates.token = tokenInput;
        }
        window.QuarryConfig.setGitHubConfig(updates);
        showToast("Saved search runner configuration.");
      }
      loadStorageAndSettings();
    } catch (err) {
      handleError(err);
    }
  });

  const copyIngestBtn = document.getElementById("cfg-copy-ingest");
  if (copyIngestBtn) {
    copyIngestBtn.addEventListener("click", async () => {
      const val = document.getElementById("cfg-ingest-secret")?.value || "";
      if (!val) return;
      try {
        await navigator.clipboard.writeText(val);
        showToast("Ingest secret copied.");
      } catch (_e) {
        showToast("Copy failed — select the field and copy manually.");
      }
    });
  }

  document.getElementById("cfg-clear-gh-btn").addEventListener("click", async () => {
    try {
      if (window.QuarryAPI.isApiMode()) {
        await window.QuarryAPI.saveSettings({ github_token: "" });
        window.QuarryConfig.setGitHubConfig({ token: "" });
        showToast("Cleared server-side access token.");
      } else {
        const ghCfg = window.QuarryConfig.getGitHubConfig();
        window.QuarryConfig.setGitHubConfig({ repo: ghCfg.repo, branch: ghCfg.branch, token: "" });
        document.getElementById("cfg-gh-token").value = "";
        showToast("Cleared access token.");
      }
      loadStorageAndSettings();
    } catch (err) {
      handleError(err);
    }
  });

  // Re-check permissions periodically and whenever the tab becomes visible again
  setInterval(refreshUser, 30000);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) refreshUser();
  });

  init();
});
