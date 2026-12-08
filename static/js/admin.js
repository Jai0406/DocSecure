// ==========================================
// ADMIN CONTROL PLANE (#/admin/*)
// ==========================================
let registryPage = 1;
let usersPage = 1;
let auditPage = 1;

let uploadDepts = [];
let uploadUserSats = new Set();
let aclEditingDoc = null;
let aclDepts = [];
let aclUserSats = new Set();

// ==========================================
// PAGE 4: ADMIN OVERVIEW (#/admin/overview)
// ==========================================
let overviewData = null;
let overviewActiveTab = "volume";
let trendGranularity = "daily";
let trendDateRange = [];
let overviewPicker = null;

function switchOverviewTab(tabKey) {
  overviewActiveTab = tabKey;
  document.querySelectorAll("[data-ov-pane]").forEach(p => {
    p.classList.toggle("hidden", p.dataset.ovPane !== tabKey);
  });
  $("volume-controls").classList.toggle("hidden", tabKey !== "volume");

  document.querySelectorAll("#overview-view-tabs .filter-tab").forEach(t => {
    const isAct = t.dataset.ovTab === tabKey;
    t.classList.toggle("active", isAct);
    if (isAct) positionSegmentedPill("overview-view-tabs", "overview-view-pill", t);
  });

  if (window.DocSecureCharts && overviewData) {
    requestAnimationFrame(() => {
      if (tabKey === "volume") {
        window.DocSecureCharts.renderTrendView(overviewData, trendGranularity, trendDateRange);
      } else if (tabKey === "ratio") {
        window.DocSecureCharts.renderDocTypes(overviewData.doc_types || []);
      } else if (tabKey === "dept") {
        window.DocSecureCharts.renderDepartments(overviewData.department_queries || []);
      } else if (tabKey === "storage") {
        window.DocSecureCharts.renderStorage(overviewData.storage || { used_mb: 0, free_mb: 500, quota_mb: 500 });
      } else if (tabKey === "overhead") {
        window.DocSecureCharts.renderOverhead(overviewData.overhead || { cache_tokens: 0, pruned_tokens: 0, llm_tokens: 0, saved_tokens: 0, raw_tokens: 0, reduction_pct: 0 });
      }
    });
  }
}

document.querySelectorAll("#overview-view-tabs .filter-tab").forEach(tab => {
  tab.addEventListener("click", () => switchOverviewTab(tab.dataset.ovTab));
});

function formatShortCalDate(d) {
  return d.toLocaleDateString("en-IN", { day: "2-digit", month: "short" });
}

function initOverviewCalendar() {
  if (overviewPicker || typeof flatpickr === "undefined") return;
  const customBtn = $("trend-custom-btn");
  overviewPicker = flatpickr("#overview-date-picker", {
    mode: "range",
    dateFormat: "Y-m-d",
    maxDate: "today",
    positionElement: customBtn,
    onOpen: () => {
      window.scrollTo(0, 0);
      document.documentElement.scrollLeft = 0;
    },
    onChange: (selectedDates) => {
      window.scrollTo(0, 0);
      document.documentElement.scrollLeft = 0;
      if (!selectedDates.length) return;
      trendDateRange = selectedDates.map(d => {
        const y = d.getFullYear();
        const m = String(d.getMonth() + 1).padStart(2, "0");
        const day = String(d.getDate()).padStart(2, "0");
        return `${y}-${m}-${day}`;
      });
      if (selectedDates.length === 2) {
        customBtn.textContent = `${formatShortCalDate(selectedDates[0])} → ${formatShortCalDate(selectedDates[1])}`;
      } else {
        customBtn.textContent = `${formatShortCalDate(selectedDates[0])} → …`;
      }
      positionSegmentedPill("trend-granularity-tabs", "trend-tab-pill", customBtn);
      if (overviewData && window.DocSecureCharts) {
        window.DocSecureCharts.renderTrendView(overviewData, "custom", trendDateRange);
      }
    },
  });
}

document.querySelectorAll("#trend-granularity-tabs .filter-tab").forEach(tab => {
  tab.addEventListener("click", (e) => {
    e.stopPropagation();
    document.querySelectorAll("#trend-granularity-tabs .filter-tab").forEach(t => t.classList.remove("active"));
    tab.classList.add("active");
    const gran = tab.dataset.gran;
    positionSegmentedPill("trend-granularity-tabs", "trend-tab-pill", tab);

    if (gran === "custom") {
      trendGranularity = "custom";
      initOverviewCalendar();
      if (overviewPicker) {
        setTimeout(() => overviewPicker.open(), 10);
      }
      if (overviewData && window.DocSecureCharts && trendDateRange.length > 0) {
        window.DocSecureCharts.renderTrendView(overviewData, "custom", trendDateRange);
      }
      return;
    }

    trendGranularity = gran;
    trendDateRange = [];
    if (overviewPicker) overviewPicker.clear();
    $("trend-custom-btn").textContent = "Custom";
    positionSegmentedPill("trend-granularity-tabs", "trend-tab-pill", tab);
    if (overviewData && window.DocSecureCharts) {
      window.DocSecureCharts.renderTrendView(overviewData, trendGranularity, []);
    }
  });
});

async function loadAdminOverview() {
  initOverviewCalendar();
  requestAnimationFrame(() => {
    switchOverviewTab(overviewActiveTab);
    const activeGran = document.querySelector("#trend-granularity-tabs .filter-tab.active");
    positionSegmentedPill("trend-granularity-tabs", "trend-tab-pill", activeGran);
  });

  try {
    const analyticsRes = await apiFetch("/admin/analytics");
    overviewData = await analyticsRes.json();
    if (overviewPicker && overviewData.server_today_ist) {
      overviewPicker.set("maxDate", overviewData.server_today_ist);
    }
    const kpis = overviewData.kpis || {};

    $("kpi-users").textContent = kpis.active_employees ?? 0;
    $("kpi-docs").textContent = kpis.indexed_documents ?? 0;
    $("kpi-queries").textContent = `${kpis.cache_hit_rate ?? 0}%`;

    const blockedCount = kpis.blocked_attempts ?? 0;
    const blockedEl = $("kpi-blocked");
    blockedEl.textContent = blockedCount;
    blockedEl.classList.toggle("danger", blockedCount > 0);
    blockedEl.classList.toggle("safe", blockedCount === 0);

    if (window.DocSecureCharts) {
      window.DocSecureCharts.renderAnalytics(overviewData, trendGranularity, trendDateRange);
    }
  } catch (err) {
    showToast(err.message, true);
  }
}

// ==========================================
// PAGE 5: REGISTRY & DRAWERS (#/admin/documents)
// ==========================================
async function loadAdminRegistry() {
  try {
    const [usersRes, docsRes] = await Promise.all([
      apiFetch("/users/list"),
      apiFetch("/documents"),
    ]);
    const usersData = await usersRes.json();
    cachedUsers = (usersData.employees || []).filter(u => u.role !== "admin");
    populateDeptSuggestions();

    const docsData = await docsRes.json();
    registryDocs = docsData.documents || [];
    renderRegistryTable();
  } catch (err) {
    showToast(err.message, true);
  }
}

const CORPORATE_DEPARTMENTS = [
  "IT",
  "Finance",
  "Human Resources",
  "Legal & Compliance",
  "Operations",
  "Engineering",
  "Sales & Marketing",
  "Security & IT",
  "Executive",
];

function getDepartmentOptions() {
  const fromUsers = cachedUsers.map(u => u.department).filter(Boolean);
  const fromDocs = registryDocs.flatMap(d => (d.allowed_departments || "").split(",").map(s => s.trim()).filter(Boolean));
  return Array.from(new Set([...CORPORATE_DEPARTMENTS, ...fromUsers, ...fromDocs])).sort();
}

function populateDeptSuggestions() {
  const opts = [`<option value="">Select department…</option>`]
    .concat(getDepartmentOptions().map(d => `<option value="${escapeHtml(d)}">${escapeHtml(d)}</option>`))
    .concat([`<option value="__other__">Other (Enter custom)…</option>`])
    .join("");
  ["upload-dept-select", "acl-dept-select", "emp-dept-select", "edit-emp-dept-select"].forEach(id => {
    if ($(id)) $(id).innerHTML = opts;
  });
}

function bindSingleDeptSelect(selectId, customInputId, onChangeCb) {
  const sel = $(selectId);
  const custom = $(customInputId);
  if (!sel || !custom) return { getValue: () => "", setValue: () => {} };

  sel.addEventListener("change", () => {
    const isOther = sel.value === "__other__";
    custom.classList.toggle("hidden", !isOther);
    if (isOther) {
      custom.value = "";
      custom.focus();
    }
    if (onChangeCb) onChangeCb();
  });

  if (onChangeCb) custom.addEventListener("input", onChangeCb);

  return {
    getValue() {
      return sel.value === "__other__" ? custom.value.trim() : sel.value.trim();
    },
    setValue(val) {
      populateDeptSuggestions();
      const clean = (val || "").trim();
      if (!clean) {
        sel.value = "";
        custom.value = "";
        custom.classList.add("hidden");
        return;
      }
      const match = Array.from(sel.options).find(o => o.value && o.value !== "__other__" && o.value.toLowerCase() === clean.toLowerCase());
      if (match) {
        sel.value = match.value;
        custom.value = "";
        custom.classList.add("hidden");
      } else {
        sel.value = "__other__";
        custom.value = clean;
        custom.classList.remove("hidden");
      }
    },
  };
}

function formatAccessSummary(doc) {
  const depts = (doc.allowed_departments || "").split(",").map(s => s.trim()).filter(Boolean);
  const sats = (doc.allowed_sats || "").split(",").map(s => s.trim()).filter(Boolean);
  if (!depts.length && !sats.length) return { label: "Admin", detail: "Administrators only" };

  const deptPart = depts.length === 0 ? "" : (depts.length === 1 ? depts[0] : `${depts[0]} +${depts.length - 1}`);
  const userPart = sats.length === 0 ? "" : `${sats.length} ${sats.length === 1 ? "user" : "users"}`;
  const label = [deptPart, userPart].filter(Boolean).join(" · ");

  const grouped = new Map();
  depts.forEach(d => grouped.set(d.toLowerCase(), { title: d, users: [] }));

  sats.forEach(sat => {
    const u = cachedUsers.find(x => x.sat_token === sat);
    const uLabel = u ? `${u.name} (${u.emp_id})` : sat.slice(0, 10);
    const uDept = (u && u.department) ? u.department : "Users";
    const key = uDept.toLowerCase();
    if (!grouped.has(key)) grouped.set(key, { title: uDept, users: [] });
    grouped.get(key).users.push(uLabel);
  });

  const detailLines = Array.from(grouped.values()).map(g =>
    g.users.length ? `${g.title}: ${g.users.join(", ")}` : `${g.title}: All department users`
  );

  return { label, detail: detailLines.join("\n") };
}

let registryFmtFilter = "all";

function renderRegistryTable() {
  const tbody = $("registry-table-body");
  const empty = $("registry-empty");
  const wrap = $("registry-table-wrap");
  const query = ($("registry-search-input")?.value || "").trim().toLowerCase();

  const filtered = registryDocs.filter(d => {
    const matchFmt = registryFmtFilter === "all" || (d.format || "").toLowerCase() === registryFmtFilter;
    const matchTxt = !query || (d.filename || "").toLowerCase().includes(query);
    return matchFmt && matchTxt;
  });

  if (!filtered.length) {
    wrap.classList.add("hidden");
    empty.classList.remove("hidden");
    $("registry-pagination")?.classList.add("hidden");
    return;
  }

  const totalRegPages = Math.max(1, Math.ceil(filtered.length / TABLE_PAGE_SIZE));
  if (registryPage > totalRegPages) registryPage = totalRegPages;
  const regSlice = filtered.slice((registryPage - 1) * TABLE_PAGE_SIZE, registryPage * TABLE_PAGE_SIZE);

  empty.classList.add("hidden");
  wrap.classList.remove("hidden");
  tbody.innerHTML = regSlice.map(d => {
    const sens = (d.sensitivity || "general").toLowerCase();
    const id = escapeHtml(d.document_id);
    const access = formatAccessSummary(d);
    return `
      <tr>
        <td class="q-hover-cell" data-full-q="${escapeHtml(d.filename)}">
          <div class="reg-name-cell">
            <span class="format-chip">${escapeHtml((d.format || "pdf").toUpperCase())}</span>
            <span class="truncate-cell">${escapeHtml(d.filename)}</span>
          </div>
        </td>
        <td><span class="badge ${sens}">${escapeHtml(sens.toUpperCase())}</span></td>
        <td class="q-hover-cell nowrap" data-full-q="${escapeHtml(access.detail)}">${escapeHtml(access.label)}</td>
        <td class="mono nowrap">${escapeHtml(formatFullIst(d.uploaded_at))}</td>
        <td class="mono nowrap">${escapeHtml(formatFullIst(d.last_activity || d.uploaded_at))}</td>
        <td class="text-right">
          <button type="button" class="row-menu-btn" data-reg-menu="${id}" aria-haspopup="true" aria-expanded="false" aria-label="Document actions">
            <svg width="18" height="18" viewBox="0 0 24 24" fill="currentColor"><circle cx="12" cy="5" r="1.8"/><circle cx="12" cy="12" r="1.8"/><circle cx="12" cy="19" r="1.8"/></svg>
          </button>
        </td>
      </tr>
    `;
  }).join("");

  tbody.querySelectorAll("[data-reg-menu]").forEach(btn => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      openRowMenu(btn, btn.dataset.regMenu);
    });
  });

  renderPagination("registry-pagination", filtered.length, registryPage, (nextPage) => {
    registryPage = nextPage;
    renderRegistryTable();
  });
}

$("registry-search-input")?.addEventListener("input", () => {
  registryPage = 1;
  renderRegistryTable();
});

$("refresh-registry-btn")?.addEventListener("click", async () => {
  await loadAdminRegistry();
  await loadAuthorizedDocuments();
  showToast("Registry refreshed");
});

document.querySelectorAll("#registry-format-tabs .filter-tab").forEach(tab => {
  tab.addEventListener("click", () => {
    document.querySelectorAll("#registry-format-tabs .filter-tab").forEach(t => t.classList.remove("active"));
    tab.classList.add("active");
    registryFmtFilter = tab.dataset.fmt;
    registryPage = 1;
    positionSegmentedPill("registry-format-tabs", "registry-tab-pill", tab);
    renderRegistryTable();
  });
});

$("purge-cache-btn").addEventListener("click", () => {
  openConfirmDialog({
    title: "Clear answer cache?",
    desc: "All cached semantic responses will be removed. Subsequent questions will run fresh retrieval.",
    confirmLabel: "Clear cache",
    onConfirm: async () => {
      await apiFetch("/cache", { method: "DELETE" });
      showToast("Answer cache cleared");
    },
  });
});

// --- DRY Access Control Factory ---
function renderChipList(containerId, items, labelFn, onRemove) {
  const el = $(containerId);
  el.innerHTML = items.map((item, i) => `
    <span class="dept-chip">
      <span>${escapeHtml(labelFn(item))}</span>
      <button type="button" data-idx="${i}" aria-label="Remove">&times;</button>
    </span>
  `).join("");
  el.classList.toggle("mb-8", items.length > 0);
  el.querySelectorAll("button").forEach(b => {
    b.addEventListener("click", () => onRemove(Number(b.dataset.idx)));
  });
}

function bindAccessControl({ prefix, getDepts, getUserSats }) {
  const deptSelect = $(`${prefix}-dept-select`);
  const customRow = $(`${prefix}-custom-dept-row`);
  const customInput = $(`${prefix}-dept-custom`);
  const customAddBtn = $(`${prefix}-dept-custom-add`);
  const userDropdown = $(`${prefix}-user-dropdown`);
  const userTrigger = $(`${prefix}-user-trigger`);
  const userTriggerText = $(`${prefix}-user-trigger-text`);
  const userSearch = $(`${prefix}-user-search`);
  const userMenu = $(`${prefix}-user-menu`);
  const userList = $(`${prefix}-user-list`);
  const userChipsPane = $(`${prefix}-user-chips`);
  const warnEl = $(`${prefix}-admin-only-warn`);

  function addDepartment(val) {
    const clean = (val || "").trim();
    if (!clean) return;
    const depts = getDepts();
    if (!depts.some(d => d.toLowerCase() === clean.toLowerCase())) {
      depts.push(clean);
    }
    sync();
  }

  function getAvailableUsers(query = "") {
    const depts = getDepts();
    if (!depts.length) return [];
    const lowerDepts = depts.map(d => d.toLowerCase());
    const q = query.trim().toLowerCase();
    const selected = getUserSats();
    return cachedUsers.filter(u =>
      !selected.has(u.sat_token) &&
      lowerDepts.includes((u.department || "").toLowerCase()) &&
      (!q || u.name.toLowerCase().includes(q) || u.emp_id.toLowerCase().includes(q))
    );
  }

  function closeUserPanel() {
    userMenu.classList.add("hidden");
    userTrigger.classList.remove("open");
  }

  function openUserPanel() {
    if (userTrigger.disabled) return;
    userSearch.value = "";
    renderUserList();
    userMenu.classList.remove("hidden");
    userTrigger.classList.add("open");
    userSearch.focus();
  }

  function renderUserList() {
    const list = getAvailableUsers(userSearch.value || "");
    const selected = getUserSats();

    if (!list.length) {
      userList.innerHTML = `<div class="menu-empty">No matching users available</div>`;
      return;
    }
    userList.innerHTML = list.map(u => `
      <button type="button" class="search-drop-item" data-sat="${escapeHtml(u.sat_token)}">
        <div>
          <div class="menu-option-title">${escapeHtml(u.name)}</div>
          <div class="menu-option-sub mono">${escapeHtml(u.emp_id)} · ${escapeHtml(u.department)}</div>
        </div>
      </button>
    `).join("");

    userList.querySelectorAll("[data-sat]").forEach(btn => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        selected.add(btn.dataset.sat);
        sync();
        renderUserList();
        userSearch.focus();
      });
    });
  }

  function sync() {
    const depts = getDepts();
    const userSats = getUserSats();
    const lowerDepts = depts.map(d => d.toLowerCase());

    for (const sat of Array.from(userSats)) {
      const u = cachedUsers.find(x => x.sat_token === sat);
      if (!u || !lowerDepts.includes((u.department || "").toLowerCase())) {
        userSats.delete(sat);
      }
    }

    const remaining = getAvailableUsers("");
    userTrigger.disabled = depts.length === 0;
    if (depts.length === 0) {
      userTriggerText.textContent = "Select a department first…";
      closeUserPanel();
    } else {
      userTriggerText.textContent = remaining.length
        ? `Select users (${remaining.length} available)…`
        : "All users in chosen departments are selected";
    }

    renderChipList(`${prefix}-dept-chips`, depts, d => d, (idx) => {
      depts.splice(idx, 1);
      sync();
    });

    const selectedUsers = Array.from(userSats)
      .map(sat => cachedUsers.find(u => u.sat_token === sat))
      .filter(Boolean);

    userChipsPane.classList.toggle("hidden", selectedUsers.length === 0);
    renderChipList(`${prefix}-user-chips`, selectedUsers, u => `${u.name} (${u.emp_id})`, (idx) => {
      const u = selectedUsers[idx];
      if (u) userSats.delete(u.sat_token);
      sync();
      if (!userMenu.classList.contains("hidden")) renderUserList();
    });

    warnEl.classList.toggle("hidden", depts.length > 0 || userSats.size > 0);
  }

  deptSelect.addEventListener("change", () => {
    const val = deptSelect.value;
    if (val === "__other__") {
      customRow.classList.remove("hidden");
      customInput.value = "";
      customInput.focus();
    } else if (val) {
      customRow.classList.add("hidden");
      addDepartment(val);
      deptSelect.value = "";
    }
  });

  function commitCustomDept() {
    addDepartment(customInput.value);
    customInput.value = "";
    customRow.classList.add("hidden");
    deptSelect.value = "";
  }

  customAddBtn.addEventListener("click", commitCustomDept);
  customInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); commitCustomDept(); }
  });

  userTrigger.addEventListener("click", (e) => {
    e.stopPropagation();
    if (userMenu.classList.contains("hidden")) openUserPanel();
    else closeUserPanel();
  });

  userSearch.addEventListener("input", renderUserList);

  document.addEventListener("click", (e) => {
    if (!userDropdown.contains(e.target)) closeUserPanel();
  });

  $(`${prefix}-select-dept-users-btn`).addEventListener("click", () => {
    const depts = getDepts();
    if (!depts.length) {
      showToast("Select at least one department first", true);
      return;
    }
    const lowerDepts = depts.map(d => d.toLowerCase());
    const selected = getUserSats();
    cachedUsers.forEach(u => {
      if (lowerDepts.includes((u.department || "").toLowerCase())) selected.add(u.sat_token);
    });
    closeUserPanel();
    sync();
  });

  return {
    resetAndSync() {
      deptSelect.value = "";
      customRow.classList.add("hidden");
      userSearch.value = "";
      closeUserPanel();
      sync();
    },
  };
}

const uploadAclCtrl = bindAccessControl({
  prefix: "upload",
  getDepts: () => uploadDepts,
  getUserSats: () => uploadUserSats,
});

const editAclCtrl = bindAccessControl({
  prefix: "acl",
  getDepts: () => aclDepts,
  getUserSats: () => aclUserSats,
});

// Dropzone & Background Upload
const dropzone = $("file-dropzone");
const fileInput = $("doc-file-input");

dropzone.addEventListener("click", () => fileInput.click());
dropzone.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") fileInput.click(); });
dropzone.addEventListener("dragover", (e) => { e.preventDefault(); dropzone.classList.add("dragover"); });
dropzone.addEventListener("dragleave", () => dropzone.classList.remove("dragover"));
dropzone.addEventListener("drop", (e) => {
  e.preventDefault();
  dropzone.classList.remove("dragover");
  if (e.dataTransfer.files.length) {
    fileInput.files = e.dataTransfer.files;
    updateDropzoneLabel();
  }
});
fileInput.addEventListener("change", updateDropzoneLabel);

function updateDropzoneLabel() {
  if (!fileInput.files.length) {
    $("dropzone-label").innerHTML = `Drop a file here or <span class="underline">browse</span>`;
    $("dropzone-sub").textContent = "PDF, DOCX, CSV or JSON";
    return;
  }
  const f = fileInput.files[0];
  const kb = Math.max(1, Math.round(f.size / 1024));
  $("dropzone-label").textContent = f.name;
  $("dropzone-sub").textContent = `${kb} KB · Ready to upload`;
}

let uploadPillTimer = null;

function syncUploadMiniPill() {
  const pill = $("upload-mini-pill");
  const iconEl = $("upload-mini-icon");
  const lbl = $("upload-mini-label");
  if (!pill) return;

  const drawerOpen = !$("drawer-upload").classList.contains("hidden");
  if (!activeUploadJob || drawerOpen) {
    pill.classList.add("hidden");
    return;
  }

  pill.classList.remove("hidden", "icon-mode", "done", "err");
  if (activeUploadJob.status === "processing") {
    pill.classList.add("icon-mode");
    pill.title = `Indexing ${activeUploadJob.filename}… Click to view progress`;
    iconEl.innerHTML = `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" y1="3" x2="12" y2="15"/></svg>`;
    lbl.classList.add("hidden");
  } else if (activeUploadJob.status === "done") {
    pill.classList.add("done");
    pill.title = "Document indexed";
    iconEl.innerHTML = `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4"><polyline points="20 6 9 17 4 12"/></svg>`;
    lbl.textContent = "Indexed";
    lbl.classList.remove("hidden");
  } else {
    pill.classList.add("err");
    pill.title = "Upload failed · Click for details";
    iconEl.innerHTML = `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4"><circle cx="12" cy="12" r="10"/><line x1="12" y1="8" x2="12" y2="12"/><line x1="12" y1="16" x2="12.01" y2="16"/></svg>`;
    lbl.textContent = "Failed";
    lbl.classList.remove("hidden");
  }
}

$("upload-mini-pill")?.addEventListener("click", () => {
  if (!activeUploadJob) return;
  $("upload-drawer-form-pane").classList.add("hidden");
  $("upload-drawer-footer").classList.add("hidden");
  $("upload-drawer-progress-pane").classList.remove("hidden");
  openDrawer("drawer-upload");
  syncUploadMiniPill();
});

$("open-upload-drawer-btn").addEventListener("click", () => {
  if (activeUploadJob && activeUploadJob.status === "processing") {
    $("upload-drawer-form-pane").classList.add("hidden");
    $("upload-drawer-footer").classList.add("hidden");
    $("upload-drawer-progress-pane").classList.remove("hidden");
    openDrawer("drawer-upload");
    syncUploadMiniPill();
    return;
  }

  activeUploadJob = null;
  syncUploadMiniPill();
  $("upload-doc-form").reset();
  uploadDepts = [];
  uploadUserSats.clear();
  populateDeptSuggestions();
  updateDropzoneLabel();
  uploadAclCtrl.resetAndSync();

  $("upload-drawer-form-pane").classList.remove("hidden");
  $("upload-drawer-progress-pane").classList.add("hidden");
  $("upload-drawer-footer").classList.remove("hidden");
  $("upload-submit-btn").disabled = false;
  openDrawer("drawer-upload");
});

$("upload-doc-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  if (!fileInput.files.length) {
    showToast("Select a file to upload", true);
    return;
  }

  const chosenFile = fileInput.files[0];
  const fd = new FormData();
  fd.append("file", chosenFile);
  fd.append("sensitivity", $("doc-sensitivity").value);
  fd.append("allowed_departments", uploadDepts.join(","));
  fd.append("allowed_employee_sats", Array.from(uploadUserSats).join(","));

  activeUploadJob = { filename: chosenFile.name, status: "processing" };
  $("upload-progress-file-meta").textContent = chosenFile.name;
  $("upload-drawer-form-pane").classList.add("hidden");
  $("upload-drawer-footer").classList.add("hidden");
  $("upload-drawer-progress-pane").classList.remove("hidden");
  $("upload-final-result").classList.add("hidden");
  setIngestStep("verify");
  syncUploadMiniPill();

  try {
    const res = await apiFetch("/upload", { method: "POST", body: fd });
    const { job_id } = await res.json();
    pollUploadProgress(job_id);
  } catch (err) {
    showUploadOutcome(err.message, true);
  }
});

function setIngestStep(activeKey) {
  const order = ["verify", "extract", "dedup", "scan", "commit"];
  const activeIdx = order.indexOf(activeKey);
  document.querySelectorAll("#upload-progress-steps .ingest-step").forEach(el => {
    const idx = order.indexOf(el.dataset.step);
    el.classList.toggle("done", idx < activeIdx);
    el.classList.toggle("active", idx === activeIdx);
  });
}

function showUploadOutcome(message, isError) {
  clearTimeout(uploadPillTimer);
  if (activeUploadJob) {
    activeUploadJob.status = isError ? "failed" : "done";
    uploadPillTimer = setTimeout(() => {
      activeUploadJob = null;
      syncUploadMiniPill();
    }, isError ? 5000 : 2800);
  }
  const banner = $("upload-final-result");
  banner.className = `status-banner mt-16 ${isError ? "error" : "success"}`;
  banner.textContent = message;
  banner.classList.remove("hidden");
  syncUploadMiniPill();
}

function pollUploadProgress(jobId) {
  const timer = setInterval(async () => {
    try {
      const res = await apiFetch(`/upload/status/${jobId}`);
      const st = await res.json();
      const msg = (st.message || "").toLowerCase();

      if (msg.includes("extract")) setIngestStep("extract");
      else if (msg.includes("dedup")) setIngestStep("dedup");
      else if (msg.includes("pii") || msg.includes("embed")) setIngestStep("scan");
      else if (msg.includes("commit")) setIngestStep("commit");

      if (st.status === "done") {
        clearInterval(timer);
        document.querySelectorAll("#upload-progress-steps .ingest-step").forEach(el => {
          el.classList.remove("active");
          el.classList.add("done");
        });
        showUploadOutcome(st.message, false);
        loadAdminRegistry();
        loadAuthorizedDocuments();
      } else if (st.status === "failed") {
        clearInterval(timer);
        showUploadOutcome(st.message, true);
      }
    } catch (err) {
      clearInterval(timer);
      showUploadOutcome(err.message, true);
    }
  }, 1200);
}

// --- Edit Access Drawer ---
function openAclDrawer(docId) {
  const doc = registryDocs.find(d => d.document_id === docId);
  if (!doc) return;
  aclEditingDoc = doc;
  aclDepts = (doc.allowed_departments || "").split(",").map(s => s.trim()).filter(Boolean);
  aclUserSats = new Set((doc.allowed_sats || "").split(",").map(s => s.trim()).filter(Boolean));

  populateDeptSuggestions();
  $("acl-sensitivity").value = (doc.sensitivity || "general").toLowerCase();
  $("acl-drawer-doc-meta").textContent = doc.filename;
  editAclCtrl.resetAndSync();
  openDrawer("drawer-acl");
}

$("save-acl-btn").addEventListener("click", async () => {
  if (!aclEditingDoc) return;
  const btn = $("save-acl-btn");
  btn.disabled = true;

  const fd = new FormData();
  fd.append("sensitivity", $("acl-sensitivity").value);
  fd.append("allowed_departments", aclDepts.join(","));
  fd.append("allowed_employee_sats", Array.from(aclUserSats).join(","));

  try {
    await apiFetch(`/documents/${aclEditingDoc.document_id}/access`, { method: "PATCH", body: fd });
    showToast("Access & sensitivity updated");
    closeAllDrawers();
    loadAdminRegistry();
    loadAuthorizedDocuments();
  } catch (err) {
    showToast(err.message, true);
  } finally {
    btn.disabled = false;
  }
});

// ==========================================
// PAGE 6: USERS & ADD/EDIT USER (#/admin/users)
// ==========================================
let allUsersList = [];

async function loadAdminUsers() {
  try {
    const res = await apiFetch("/users/list");
    const data = await res.json();
    allUsersList = (data.employees || []).filter(u => u.role !== "admin");
    cachedUsers = allUsersList;
    renderUsersTable();
  } catch (err) {
    showToast(err.message, true);
  }
}

function renderUsersTable() {
  const q = ($("users-search-input").value || "").trim().toLowerCase();
  const list = allUsersList.filter(u =>
    !q ||
    (u.name || "").toLowerCase().includes(q) ||
    (u.emp_id || "").toLowerCase().includes(q) ||
    (u.department || "").toLowerCase().includes(q)
  );

  const totalUserPages = Math.max(1, Math.ceil(list.length / TABLE_PAGE_SIZE));
  if (usersPage > totalUserPages) usersPage = totalUserPages;
  const userSlice = list.slice((usersPage - 1) * TABLE_PAGE_SIZE, usersPage * TABLE_PAGE_SIZE);

  const tbody = $("iam-table-body");
  tbody.innerHTML = userSlice.map(u => {
    const masked = u.sat_token ? `${u.sat_token.slice(0, 8)}••••${u.sat_token.slice(-4)}` : "";
    return `
      <tr>
        <td class="mono">${escapeHtml(u.emp_id)}</td>
        <td>${escapeHtml(u.name)}</td>
        <td>${escapeHtml(u.department)}</td>
        <td>${escapeHtml(u.job_title || "—")}</td>
        <td class="mono">
          ${escapeHtml(masked)}
          <button type="button" class="btn-ghost sm" data-copy-sat="${escapeHtml(u.sat_token)}">Copy</button>
        </td>
        <td class="text-right">
          <button type="button" class="btn-secondary sm" data-edit-emp="${escapeHtml(u.emp_id)}">Edit user</button>
        </td>
      </tr>
    `;
  }).join("");

  tbody.querySelectorAll("[data-copy-sat]").forEach(btn => {
    btn.addEventListener("click", () => {
      navigator.clipboard.writeText(btn.dataset.copySat);
      showToast("Access token copied");
    });
  });

  tbody.querySelectorAll("[data-edit-emp]").forEach(btn => {
    btn.addEventListener("click", () => openEditUserDrawer(btn.dataset.editEmp));
  });

  renderPagination("users-pagination", list.length, usersPage, (nextPage) => {
    usersPage = nextPage;
    renderUsersTable();
  });
}

const addUserDeptCtrl = bindSingleDeptSelect("emp-dept-select", "emp-dept-custom", () => {
  $("err-emp-dept").classList.toggle("hidden", addUserDeptCtrl.getValue().length > 0);
});
const editUserDeptCtrl = bindSingleDeptSelect("edit-emp-dept-select", "edit-emp-dept-custom");

let addDojPicker = null;
let editDojPicker = null;

function ensureUserDojPickers() {
  if (typeof flatpickr === "undefined") return;
  if (!addDojPicker && $("emp-doj-input")) {
    addDojPicker = flatpickr("#emp-doj-input", {
      dateFormat: "Y-m-d",
      maxDate: "today",
      defaultDate: "today",
    });
  }
  if (!editDojPicker && $("edit-emp-doj")) {
    editDojPicker = flatpickr("#edit-emp-doj", {
      dateFormat: "Y-m-d",
      maxDate: "today",
    });
  }
}

let editingEmpId = null;

function openEditUserDrawer(empId) {
  const user = allUsersList.find(u => u.emp_id === empId);
  if (!user) return;
  ensureUserDojPickers();
  editingEmpId = empId;
  $("edit-user-emp-meta").textContent = user.emp_id;
  $("edit-emp-id").value = user.emp_id || "";
  $("edit-emp-fname").value = user.first_name || "";
  $("edit-emp-lname").value = user.last_name || "";
  editUserDeptCtrl.setValue(user.department || "");
  $("edit-emp-title").value = user.job_title || "";
  $("edit-emp-email").value = user.email || "";
  $("edit-emp-mgr").value = user.reporting_manager || "";
  $("edit-emp-level").value = user.career_level || "CL-8";
  if (editDojPicker) {
    editDojPicker.setDate(user.date_of_joining || new Date(), true);
  } else {
    $("edit-emp-doj").value = user.date_of_joining || "";
  }
  openDrawer("drawer-edit-user");
}

$("edit-user-form")?.addEventListener("submit", async (e) => {
  e.preventDefault();
  if (!editingEmpId) return;
  const payload = {
    emp_id: $("edit-emp-id").value.trim().toUpperCase(),
    first_name: $("edit-emp-fname").value.trim(),
    last_name: $("edit-emp-lname").value.trim(),
    department: editUserDeptCtrl.getValue(),
    job_title: $("edit-emp-title").value.trim(),
    email: $("edit-emp-email").value.trim(),
    reporting_manager: $("edit-emp-mgr").value.trim(),
    career_level: $("edit-emp-level").value,
    date_of_joining: $("edit-emp-doj").value.trim(),
  };
  if (!/^EMP-\d{3,}$/i.test(payload.emp_id)) {
    showToast("Employee ID must match EMP-101", true);
    return;
  }
  if (!payload.first_name || !payload.last_name || !payload.department || !payload.job_title || !payload.email || !payload.reporting_manager || !payload.date_of_joining) {
    showToast("All fields are required", true);
    return;
  }
  const btn = $("edit-user-submit-btn");
  btn.disabled = true;
  try {
    await apiFetch(`/users/${editingEmpId}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    closeAllDrawers();
    showToast("User details updated");
    await loadAdminUsers();
  } catch (err) {
    showToast(err.message, true);
  } finally {
    btn.disabled = false;
  }
});

$("users-search-input").addEventListener("input", () => {
  usersPage = 1;
  renderUsersTable();
});

$("open-add-user-drawer-btn").addEventListener("click", () => {
  ensureUserDojPickers();
  $("create-user-form").reset();
  addUserDeptCtrl.setValue("");
  $("emp-level-select").value = "CL-8";
  if (addDojPicker) addDojPicker.setDate(new Date(), true);
  document.querySelectorAll("#create-user-form .field-error").forEach(el => el.classList.add("hidden"));
  openDrawer("drawer-add-user");
});

function validateUserForm() {
  let valid = true;
  const empId = $("emp-id-input").value.trim();
  const okEmp = /^EMP-\d{3,}$/i.test(empId);
  $("err-emp-id").classList.toggle("hidden", okEmp);
  if (!okEmp) valid = false;

  const okDept = addUserDeptCtrl.getValue().length > 0;
  $("err-emp-dept").classList.toggle("hidden", okDept);
  if (!okDept) valid = false;

  const checks = [
    ["emp-fname-input", "err-emp-fname", v => v.length > 0],
    ["emp-lname-input", "err-emp-lname", v => v.length > 0],
    ["emp-title-input", "err-emp-title", v => v.length > 0],
    ["emp-email-input", "err-emp-email", v => /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(v)],
    ["emp-mgr-input", "err-emp-mgr", v => v.length > 0],
    ["emp-doj-input", "err-emp-doj", v => v.length > 0],
  ];
  for (const [inpId, errId, fn] of checks) {
    const ok = fn($(inpId).value.trim());
    $(errId).classList.toggle("hidden", ok);
    if (!ok) valid = false;
  }
  return valid;
}

$("emp-id-input").addEventListener("blur", () => {
  const ok = /^EMP-\d{3,}$/i.test($("emp-id-input").value.trim());
  $("err-emp-id").classList.toggle("hidden", ok);
});

$("create-user-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  if (!validateUserForm()) return;

  const btn = $("create-user-submit-btn");
  btn.disabled = true;
  const payload = {
    emp_id: $("emp-id-input").value.trim().toUpperCase(),
    first_name: $("emp-fname-input").value.trim(),
    last_name: $("emp-lname-input").value.trim(),
    department: addUserDeptCtrl.getValue(),
    job_title: $("emp-title-input").value.trim(),
    email: $("emp-email-input").value.trim(),
    reporting_manager: $("emp-mgr-input").value.trim(),
    career_level: $("emp-level-select").value,
    date_of_joining: $("emp-doj-input").value.trim(),
  };

  try {
    const res = await apiFetch("/users/create", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    closeAllDrawers();
    loadAdminUsers();
    openTokenRevealModal("User created", data.sat_token);
  } catch (err) {
    showToast(err.message, true);
  } finally {
    btn.disabled = false;
  }
});

function openTokenRevealModal(heading, tokenValue) {
  $("token-modal-title").textContent = heading;
  $("modal-sat-value").textContent = tokenValue;
  $("modal-backdrop").classList.remove("hidden");
  $("token-modal").classList.remove("hidden");
}

$("reset-sat-btn")?.addEventListener("click", () => {
  if (!editingEmpId) return;
  const targetEmp = editingEmpId;
  const userObj = allUsersList.find(u => u.emp_id === targetEmp);
  const displayName = userObj ? `${userObj.name} (${targetEmp})` : targetEmp;

  openConfirmDialog({
    title: `Reset SAT for ${displayName}?`,
    desc: "Their current Secure Access Token will be invalidated immediately and a new token will be generated.",
    confirmLabel: "Reset SAT",
    onConfirm: async () => {
      const res = await apiFetch(`/users/${encodeURIComponent(targetEmp)}/reset-sat`, {
        method: "POST",
      });
      const data = await res.json();
      closeAllDrawers();
      await loadAdminUsers();
      openTokenRevealModal("Secure Access Token reset", data.sat_token);
    },
  });
});

$("modal-copy-sat-btn").addEventListener("click", () => {
  navigator.clipboard.writeText($("modal-sat-value").textContent);
  showToast("Access token copied");
});

$("token-modal-close-btn").addEventListener("click", closeAllModals);

// ==========================================
// PAGE 7: AUDIT LOG (#/admin/audit)
// ==========================================
let auditStatusFilter = "all";

async function loadAdminAudit() {
  try {
    const res = await apiFetch("/audit?limit=300");
    const data = await res.json();
    auditLogs = data.audit_log || [];
    auditPage = 1;
    renderAuditTable();
  } catch (err) {
    showToast(err.message, true);
  }
}

function matchesEngineFilter(engineRaw, filter) {
  if (filter === "all") return true;
  const e = (engineRaw || "").toLowerCase();
  if (filter === "cache") return e.startsWith("semantic-cache");
  if (filter === "local") return e.includes("local/");
  if (filter === "cloud") return e.startsWith("groq/") || e.startsWith("gemini/") || e.startsWith("openrouter/");
  return true;
}

function formatBlockedStatusLabel(engineRaw) {
  const e = (engineRaw || "").toLowerCase();
  if (e.includes("acl")) return "BLOCKED · ACL";
  if (e.includes("guardrail")) return "BLOCKED · GUARDRAIL";
  return "BLOCKED";
}

function renderAuditTable() {
  const q = ($("audit-search-input").value || "").trim().toLowerCase();
  const engFilter = $("audit-engine-select").value;

  const filtered = auditLogs.filter(l => {
    const matchStatus =
      auditStatusFilter === "all" ||
      (auditStatusFilter === "blocked" && l.access_denied) ||
      (auditStatusFilter === "allowed" && !l.access_denied);
    const matchEngine = matchesEngineFilter(l.engine_used, engFilter);
    const matchText =
      !q ||
      (l.question || "").toLowerCase().includes(q) ||
      (l.employee_name || "").toLowerCase().includes(q) ||
      (l.emp_id || "").toLowerCase().includes(q);
    return matchStatus && matchEngine && matchText;
  });

  const tbody = $("audit-table-body");
  const emptyEl = $("audit-empty");
  const wrapEl = $("audit-table-wrap");

  if (!filtered.length) {
    wrapEl.classList.add("hidden");
    emptyEl.classList.remove("hidden");
    $("audit-pagination")?.classList.add("hidden");
    return;
  }

  const totalAuditPages = Math.max(1, Math.ceil(filtered.length / TABLE_PAGE_SIZE));
  if (auditPage > totalAuditPages) auditPage = totalAuditPages;
  const slice = filtered.slice((auditPage - 1) * TABLE_PAGE_SIZE, auditPage * TABLE_PAGE_SIZE);

  emptyEl.classList.add("hidden");
  wrapEl.classList.remove("hidden");

  tbody.innerHTML = slice.map(l => `
    <tr class="${l.access_denied ? "blocked-row" : ""}">
      <td class="nowrap">${escapeHtml(l.employee_name)} <span class="mono" style="color:#94a3b8;">(${escapeHtml(l.emp_id)})</span></td>
      <td class="nowrap">${escapeHtml(l.department)}</td>
      <td class="q-hover-cell" data-full-q="${escapeHtml(l.question)}">
        <div class="truncate-cell">${escapeHtml(l.question)}</div>
      </td>
      <td class="mono nowrap">${escapeHtml(formatFullIst(l.timestamp))}</td>
      <td class="mono nowrap">${l.access_denied ? "—" : escapeHtml(formatEngineLabel(l.engine_used))}</td>
      <td><span class="badge ${l.access_denied ? "danger" : "success"}">${l.access_denied ? formatBlockedStatusLabel(l.engine_used) : "OK"}</span></td>
    </tr>
  `).join("");

  renderPagination("audit-pagination", filtered.length, auditPage, (nextPage) => {
    auditPage = nextPage;
    renderAuditTable();
  });
}

$("audit-search-input").addEventListener("input", () => {
  auditPage = 1;
  renderAuditTable();
});
$("audit-engine-select").addEventListener("change", () => {
  auditPage = 1;
  renderAuditTable();
});

document.querySelectorAll("#audit-status-tabs .filter-tab").forEach(tab => {
  tab.addEventListener("click", () => {
    document.querySelectorAll("#audit-status-tabs .filter-tab").forEach(t => t.classList.remove("active"));
    tab.classList.add("active");
    auditStatusFilter = tab.dataset.status;
    auditPage = 1;
    positionSegmentedPill("audit-status-tabs", "audit-tab-pill", tab);
    renderAuditTable();
  });
});

$("open-my-activity-btn").addEventListener("click", async () => {
  openDrawer("drawer-activity");
  const list = $("prof-activity-list");
  const empty = $("prof-activity-empty");
  list.innerHTML = `<div class="empty-inline">Loading activity…</div>`;
  empty.classList.add("hidden");
  try {
    const res = await apiFetch("/me/activity?limit=10");
    const data = await res.json();
    const items = data.activity || [];
    if (!items.length) {
      empty.classList.remove("hidden");
      list.innerHTML = "";
      return;
    }
    empty.classList.add("hidden");
    list.innerHTML = items.map(a => `
      <div class="activity-row">
        <div>
          <div class="activity-q" title="${escapeHtml(a.question)}">${escapeHtml(a.question)}</div>
          <div class="activity-meta">${escapeHtml(formatIstTimestamp(a.timestamp))} · ${escapeHtml(formatEngineLabel(a.engine_used))}</div>
        </div>
        <span class="badge ${a.access_denied ? "danger" : "success"}">${a.access_denied ? "BLOCKED" : "ALLOWED"}</span>
      </div>
    `).join("");
  } catch (err) {
    list.innerHTML = "";
    showToast(err.message, true);
  }
});

$("refresh-audit-btn").addEventListener("click", async () => {
  await loadAdminAudit();
  showToast("Audit log refreshed");
});

$("export-audit-btn").addEventListener("click", async () => {
  try {
    const res = await apiFetch("/audit/export");
    const blob = await res.blob();
    const disp = res.headers.get("Content-Disposition") || "";
    const match = disp.match(/filename=([^;]+)/);
    const filename = match ? match[1].trim() : "DocSecure_Audit.csv";

    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
    showToast("Audit CSV exported");
  } catch (err) {
    showToast(err.message, true);
  }
});