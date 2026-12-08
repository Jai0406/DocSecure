// ==========================================
// PAGE 2 & 3: FILES VAULT (#/vault) & PROFILE (#/profile)
// ==========================================
let vaultPage = 1;
let vaultFmtFilter = "all";

async function loadAuthorizedDocuments() {
  $("vault-loading-grid").classList.remove("hidden");
  $("user-docs-grid").classList.add("hidden");
  $("vault-empty-state").classList.add("hidden");

  try {
    const res = await apiFetch("/documents");
    const data = await res.json();
    authorizedDocs = data.documents || [];

    const select = $("target-doc-select");
    const prev = select.value;
    select.innerHTML = `<option value="">All my documents (${authorizedDocs.length})</option>` +
      authorizedDocs.map(d => `<option value="${escapeHtml(d.document_id)}">${escapeHtml(d.filename)}</option>`).join("");
    select.value = prev;
    syncScopeChip();

    renderVaultCards();
  } catch (err) {
    showToast(err.message, true);
  } finally {
    $("vault-loading-grid").classList.add("hidden");
  }
}

function renderVaultCards() {
  const query = ($("vault-search-input").value || "").trim().toLowerCase();
  const filtered = authorizedDocs.filter(d => {
    const matchFmt = vaultFmtFilter === "all" || (d.format || "").toLowerCase() === vaultFmtFilter;
    const matchTxt = !query || (d.filename || "").toLowerCase().includes(query);
    return matchFmt && matchTxt;
  });

  const grid = $("user-docs-grid");
  const empty = $("vault-empty-state");

  if (!filtered.length) {
    grid.classList.add("hidden");
    empty.classList.remove("hidden");
    $("files-pagination")?.classList.add("hidden");
    return;
  }

  const totalVaultPages = Math.max(1, Math.ceil(filtered.length / TABLE_PAGE_SIZE));
  if (vaultPage > totalVaultPages) vaultPage = totalVaultPages;
  const vaultSlice = filtered.slice((vaultPage - 1) * TABLE_PAGE_SIZE, vaultPage * TABLE_PAGE_SIZE);

  empty.classList.add("hidden");
  grid.classList.remove("hidden");

  const body = $("files-table-body");
  body.innerHTML = vaultSlice.map(d => {
    const sens = (d.sensitivity || "general").toLowerCase();
    const fmt = (d.format || "pdf").toUpperCase();
    const id = escapeHtml(d.document_id);
    return `
      <tr>
        <td>
          <div class="file-name-cell">
            <span class="format-chip">${escapeHtml(fmt)}</span>
            <button type="button" class="file-name-btn" data-ask-doc="${id}" title="${escapeHtml(d.filename)}">${escapeHtml(d.filename)}</button>
          </div>
        </td>
        <td class="mono nowrap">${escapeHtml(formatFullIst(d.uploaded_at))}</td>
        <td class="mono nowrap">${escapeHtml(formatFullIst(d.last_activity || d.uploaded_at))}</td>
        <td><span class="badge ${sens}">${escapeHtml(sens.toUpperCase())}</span></td>
        <td class="text-right">
          <button type="button" class="row-menu-btn" data-row-menu="${id}" aria-haspopup="true" aria-expanded="false" aria-label="File actions">
            <svg width="18" height="18" viewBox="0 0 24 24" fill="currentColor"><circle cx="12" cy="5" r="1.8"/><circle cx="12" cy="12" r="1.8"/><circle cx="12" cy="19" r="1.8"/></svg>
          </button>
        </td>
      </tr>`;
  }).join("");

  body.querySelectorAll("[data-ask-doc]").forEach(btn => {
    btn.addEventListener("click", () => askAboutDoc(btn.dataset.askDoc));
  });
  body.querySelectorAll("[data-row-menu]").forEach(btn => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      openRowMenu(btn, btn.dataset.rowMenu);
    });
  });

  renderPagination("files-pagination", filtered.length, vaultPage, (nextPage) => {
    vaultPage = nextPage;
    renderVaultCards();
  });
}

function askAboutDoc(docId) {
  $("target-doc-select").value = docId;
  syncScopeChip();
  if (currentRoute() !== "ask") location.hash = "#/ask";
  requestAnimationFrame(() => startNewChatSession());
}

// --- Three-dot floating menu ---
let rowMenuEl = null;
let rowMenuAnchor = null;

function closeRowMenu() {
  if (rowMenuEl) { rowMenuEl.remove(); rowMenuEl = null; }
  if (rowMenuAnchor) { rowMenuAnchor.setAttribute("aria-expanded", "false"); rowMenuAnchor = null; }
}

function openRowMenu(anchorBtn, docId) {
  closeRowMenu();
  const doc = registryDocs.find(d => d.document_id === docId) || authorizedDocs.find(d => d.document_id === docId);
  if (!doc) return;
  const isAdmin = currentUser && currentUser.role === "admin";

  const menu = document.createElement("div");
  menu.className = "floating-menu row-menu";
  menu.setAttribute("role", "menu");
  menu.innerHTML = `
    <button type="button" class="menu-item" data-act="ask" role="menuitem">
      <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 3l1.9 5.8a2 2 0 0 0 1.3 1.3L21 12l-5.8 1.9a2 2 0 0 0-1.3 1.3L12 21l-1.9-5.8a2 2 0 0 0-1.3-1.3L3 12l5.8-1.9a2 2 0 0 0 1.3-1.3L12 3z"/></svg>
      <span>Ask file</span>
    </button>
    ${isAdmin ? `
    <button type="button" class="menu-item" data-act="access" role="menuitem">
      <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/></svg>
      <span>Edit access</span>
    </button>
    <button type="button" class="menu-item" data-act="rename" role="menuitem">
      <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4z"/></svg>
      <span>Rename</span>
    </button>` : ""}
    <button type="button" class="menu-item" data-act="props" role="menuitem">
      <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="10"/><line x1="12" y1="16" x2="12" y2="12"/><line x1="12" y1="8" x2="12.01" y2="8"/></svg>
      <span>Properties</span>
    </button>
    ${isAdmin ? `
    <div class="menu-divider"></div>
    <button type="button" class="menu-item danger" data-act="delete" role="menuitem">
      <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6M14 11v6"/></svg>
      <span>Delete</span>
    </button>` : ""}
  `;
  document.body.appendChild(menu);

  const r = anchorBtn.getBoundingClientRect();
  const mw = menu.offsetWidth;
  const mh = menu.offsetHeight;
  let top = r.bottom + 6;
  if (top + mh > window.innerHeight - 8) top = Math.max(8, r.top - mh - 6);
  const left = Math.max(8, Math.min(r.right - mw, window.innerWidth - mw - 8));
  menu.style.top = `${top}px`;
  menu.style.left = `${left}px`;

  rowMenuEl = menu;
  rowMenuAnchor = anchorBtn;
  anchorBtn.setAttribute("aria-expanded", "true");

  menu.querySelectorAll("[data-act]").forEach(item => {
    item.addEventListener("click", () => {
      const act = item.dataset.act;
      closeRowMenu();
      if (act === "ask") askAboutDoc(docId);
      else if (act === "access") openAclDrawer(docId);
      else if (act === "rename") openRenameDialog(doc);
      else if (act === "props") openPropsDialog(doc);
      else if (act === "delete") confirmDeleteDoc(doc);
    });
  });
}

document.addEventListener("click", closeRowMenu);
window.addEventListener("scroll", closeRowMenu, true);
window.addEventListener("resize", closeRowMenu);

// --- Delete ---
function confirmDeleteDoc(doc) {
  openConfirmDialog({
    title: `Delete '${doc.filename}'?`,
    desc: "This permanently removes the file, its vector chunks, and clears the semantic cache.",
    confirmLabel: "Delete",
    onConfirm: async () => {
      await apiFetch(`/documents/${doc.document_id}`, { method: "DELETE" });
      showToast("File deleted");
      await loadAuthorizedDocuments();
      if (currentUser && currentUser.role === "admin") loadAdminRegistry();
    },
  });
}

// --- Rename (Extension Locked) ---
let renameTarget = null;
let renameLockedExt = "";

function splitFilename(name) {
  const idx = name.lastIndexOf(".");
  if (idx > 0 && idx < name.length - 1) {
    return { base: name.slice(0, idx), ext: name.slice(idx) };
  }
  return { base: name, ext: "" };
}

function openRenameDialog(doc) {
  renameTarget = doc;
  lastFocusedTrigger = document.activeElement;
  const { base, ext } = splitFilename(doc.filename || "");
  renameLockedExt = ext;

  $("rename-input").value = base;
  const extBadge = $("rename-ext-badge");
  if (ext) {
    extBadge.textContent = ext;
    extBadge.classList.remove("hidden");
  } else {
    extBadge.classList.add("hidden");
  }

  $("modal-backdrop").classList.remove("hidden");
  $("rename-dialog").classList.remove("hidden");
  $("rename-input").focus();
  $("rename-input").select();
}

$("rename-cancel-btn").addEventListener("click", closeAllModals);

$("rename-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  if (!renameTarget) return;
  let baseName = $("rename-input").value.trim();
  if (!baseName) return;

  if (renameLockedExt && baseName.toLowerCase().endsWith(renameLockedExt.toLowerCase())) {
    baseName = baseName.slice(0, -renameLockedExt.length).trim();
  }
  if (!baseName) return;

  const finalName = `${baseName}${renameLockedExt}`;
  const btn = $("rename-submit-btn");
  btn.disabled = true;
  try {
    const fd = new FormData();
    fd.append("new_name", finalName);
    await apiFetch(`/documents/${renameTarget.document_id}/rename`, { method: "PATCH", body: fd });
    closeAllModals();
    showToast("File renamed");
    await loadAuthorizedDocuments();
    if (currentUser && currentUser.role === "admin") loadAdminRegistry();
  } catch (err) {
    showToast(err.message, true);
  } finally {
    btn.disabled = false;
  }
});

// --- Properties ---
function openPropsDialog(d) {
  const rows = [
    ["Name", d.filename || "—"],
    ["Size", d.file_size_kb || "—"],
    ["Uploaded on", formatFullIst(d.uploaded_at)],
    ["Pages", d.total_pages || 1],
  ];
  $("props-list").innerHTML = rows.map(([k, v]) =>
    `<dt>${escapeHtml(k)}</dt><dd>${escapeHtml(String(v))}</dd>`
  ).join("");

  lastFocusedTrigger = document.activeElement;
  $("modal-backdrop").classList.remove("hidden");
  $("props-dialog").classList.remove("hidden");
  $("props-close-btn").focus();
}

$("props-close-btn").addEventListener("click", closeAllModals);

$("vault-search-input").addEventListener("input", () => {
  vaultPage = 1;
  renderVaultCards();
});
$("refresh-vault-btn").addEventListener("click", async () => {
  await loadAuthorizedDocuments();
  showToast("Files refreshed");
});

document.querySelectorAll("#vault-format-tabs .filter-tab").forEach(tab => {
  tab.addEventListener("click", () => {
    document.querySelectorAll("#vault-format-tabs .filter-tab").forEach(t => t.classList.remove("active"));
    tab.classList.add("active");
    vaultFmtFilter = tab.dataset.fmt;
    vaultPage = 1;
    positionSegmentedPill("vault-format-tabs", "vault-tab-pill", tab);
    renderVaultCards();
  });
});

// ==========================================
// PAGE 3: PROFILE (#/profile)
// ==========================================
let tokenVisible = false;

function formatDojDisplay(isoDate) {
  if (!isoDate) return "—";
  try {
    const parts = isoDate.split("-");
    if (parts.length !== 3) return isoDate;
    const d = new Date(Number(parts[0]), Number(parts[1]) - 1, Number(parts[2]));
    if (isNaN(d.getTime())) return isoDate;
    return d.toLocaleDateString("en-IN", { day: "2-digit", month: "short", year: "numeric" });
  } catch (_) {
    return isoDate;
  }
}

async function renderProfilePage() {
  if (!currentUser) return;
  const isAdmin = currentUser.role === "admin";
  const name = isAdmin ? "Admin" : (currentUser.name || "Employee");
  const initials = isAdmin ? "AD" : name.split(" ").map(w => w[0]).join("").slice(0, 2).toUpperCase();

  $("prof-avatar-lg").textContent = initials;
  $("prof-full-name").textContent = name;
  $("prof-role-badge").textContent = currentUser.role.toUpperCase();
  $("prof-emp-id").textContent = currentUser.emp_id;
  $("prof-dept").textContent = currentUser.department || "—";
  $("prof-title").textContent = currentUser.job_title || "—";
  $("prof-email").textContent = currentUser.email || "—";
  $("prof-manager").textContent = currentUser.reporting_manager || "—";
  $("prof-career-level").textContent = currentUser.career_level || (isAdmin ? "CL-1" : "CL-8");
  $("prof-doj").textContent = formatDojDisplay(currentUser.date_of_joining);

  tokenVisible = false;
  $("prof-token-hint")?.classList.toggle("hidden", isAdmin);
  $("prof-token-text").textContent = `${satToken.slice(0, 8)}••••••••••••••••${satToken.slice(-4)}`;
  $("prof-toggle-token-btn").textContent = "Show";

  try {
    const res = await apiFetch("/documents");
    const data = await res.json();
    authorizedDocs = data.documents || [];
  } catch (_) {}

  const count = authorizedDocs.length;
  const countEl = $("prof-files-count");
  const subEl = $("prof-files-sub");
  if (countEl) {
    countEl.textContent = String(count);
    countEl.classList.toggle("danger", count === 0);
    countEl.classList.toggle("safe", count > 0);
  }
  if (subEl) {
    if (isAdmin) {
      subEl.textContent = count === 1 ? "1 total indexed file in vault" : "Files Access granted";
    } else if (count === 0) {
      subEl.textContent = "No files assigned to your account";
    } else {
      subEl.textContent = count === 1 ? "1 file cleared for your session" : `${count} files cleared for your session`;
    }
  }
}

$("prof-toggle-token-btn").addEventListener("click", () => {
  tokenVisible = !tokenVisible;
  $("prof-token-text").textContent = tokenVisible
    ? satToken
    : `${satToken.slice(0, 8)}••••••••••••••••${satToken.slice(-4)}`;
  $("prof-toggle-token-btn").textContent = tokenVisible ? "Hide" : "Show";
});

$("prof-copy-token-btn").addEventListener("click", () => {
  navigator.clipboard.writeText(satToken);
  showToast("Access token copied");
});