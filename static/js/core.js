// ==========================================
// DOCSECURE CORE: SHARED STATE & UI PRIMITIVES
// ==========================================
const STORAGE_KEY = "docsecure_sat_token";
const PREF_MODE_KEY = "docsecure_default_mode";
const BOOT_FLAG_KEY = "docsecure_boot_played";
const TABLE_PAGE_SIZE = 9;

let satToken = sessionStorage.getItem(STORAGE_KEY) || "";
let currentUser = null;
let queryMode = localStorage.getItem(PREF_MODE_KEY) || "turbo";

// Shared Collections & Upload State
let authorizedDocs = [];
let cachedUsers = [];
let registryDocs = [];
let auditLogs = [];
let activeUploadJob = null;

const $ = (id) => document.getElementById(id);

function showToast(msg, isError = false, options = {}) {
  const { duration = 3200, onClick = null } = options;
  const container = $("toast-container");
  while (container.children.length >= 3) {
    container.firstChild.remove();
  }
  const el = document.createElement("div");
  el.className = `toast${isError ? " err" : ""}${onClick ? " clickable" : ""}`;
  el.setAttribute("role", isError ? "alert" : "status");
  el.innerHTML = `<span>${isError ? "!" : "✓"}</span><span>${escapeHtml(msg)}</span>`;

  if (typeof onClick === "function") {
    el.addEventListener("click", () => {
      el.remove();
      onClick();
    });
  }

  container.appendChild(el);
  setTimeout(() => el.remove(), duration);
}

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function formatEngineLabel(raw) {
  if (!raw) return "Unknown";
  if (raw.startsWith("semantic-cache")) {
    const inner = raw.replace(/^semantic-cache\s*\(|\)$/g, "");
    return `Cache · ${formatEngineLabel(inner)}`;
  }
  if (raw.startsWith("groq/")) return `Groq · ${raw.split("/").pop()}`;
  if (raw.startsWith("gemini/")) return `Gemini · ${raw.slice(7)}`;
  if (raw.startsWith("openrouter/")) return `OpenRouter · ${raw.split("/").pop().replace(":free", "")}`;
  if (raw.startsWith("local/")) return `Local · ${raw.slice(6).replace(/\s*\(.*\)/, "")}`;
  if (raw === "retrieval/no-match") return "No matching documents";
  return raw;
}

function formatIstTimestamp(utcStr) {
  if (!utcStr) return "—";
  try {
    const iso = utcStr.includes("T") ? utcStr : utcStr.replace(" ", "T") + "Z";
    const d = new Date(iso);
    if (isNaN(d.getTime())) return utcStr;
    return d.toLocaleString("en-IN", {
      timeZone: "Asia/Kolkata",
      day: "2-digit",
      month: "short",
      hour: "2-digit",
      minute: "2-digit",
      hour12: true,
    });
  } catch (_) {
    return utcStr;
  }
}

function formatFullIst(utcStr) {
  if (!utcStr) return "—";
  try {
    const iso = utcStr.includes("T") ? utcStr : utcStr.replace(" ", "T") + "Z";
    const d = new Date(iso);
    if (isNaN(d.getTime())) return utcStr;
    const date = d.toLocaleDateString("en-IN", { timeZone: "Asia/Kolkata", day: "2-digit", month: "short", year: "numeric" });
    const time = d.toLocaleTimeString("en-IN", { timeZone: "Asia/Kolkata", hour: "2-digit", minute: "2-digit", hour12: true }).toUpperCase();
    return `${date}, ${time}`;
  } catch (_) {
    return utcStr;
  }
}

async function apiFetch(path, options = {}) {
  const headers = { ...(options.headers || {}) };
  if (satToken) headers["X-Sat-Token"] = satToken;
  const res = await fetch(path, { ...options, headers });
  if (res.status === 401 && currentUser) {
    signOut("Your session has ended.");
    throw new Error("Your session has ended.");
  }
  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try {
      const errJson = await res.json();
      detail = errJson.detail || detail;
    } catch (_) {}
    throw new Error(detail);
  }
  return res;
}

function renderPagination(containerId, totalItems, currentPage, onPageChange) {
  const el = $(containerId);
  if (!el) return;
  if (totalItems <= 0) {
    el.classList.add("hidden");
    el.innerHTML = "";
    return;
  }

  const totalPages = Math.max(1, Math.ceil(totalItems / TABLE_PAGE_SIZE));
  const safePage = Math.min(Math.max(1, currentPage), totalPages);
  const startIdx = (safePage - 1) * TABLE_PAGE_SIZE + 1;
  const endIdx = Math.min(totalItems, safePage * TABLE_PAGE_SIZE);

  el.classList.remove("hidden");
  el.innerHTML = `
    <span class="page-range-info mono">Showing ${startIdx}–${endIdx} of ${totalItems}</span>
    <div class="page-controls">
      <button type="button" class="btn-ghost sm" data-page-act="prev" ${safePage <= 1 ? "disabled" : ""}>← Prev</button>
      <span class="page-indicator mono">Page ${safePage} of ${totalPages}</span>
      <button type="button" class="btn-ghost sm" data-page-act="next" ${safePage >= totalPages ? "disabled" : ""}>Next →</button>
    </div>
  `;

  el.querySelector("[data-page-act='prev']")?.addEventListener("click", () => {
    if (safePage > 1) onPageChange(safePage - 1);
  });
  el.querySelector("[data-page-act='next']")?.addEventListener("click", () => {
    if (safePage < totalPages) onPageChange(safePage + 1);
  });
}

function positionSidebarPill(activeEl) {
  const pill = $("nav-active-pill");
  if (!pill || !activeEl) return;
  pill.style.opacity = "1";
  pill.style.transform = `translateY(${activeEl.offsetTop}px)`;
}

function positionSegmentedPill(containerId, pillId, activeBtn) {
  const pill = $(pillId);
  if (!pill || !activeBtn) return;
  pill.style.width = `${activeBtn.offsetWidth}px`;
  pill.style.transform = `translateX(${activeBtn.offsetLeft - 3}px)`;
}

// ==========================================
// DRAWER & CONFIRMATION DIALOG MANAGERS
// ==========================================
let lastFocusedTrigger = null;
let confirmCallback = null;

function openDrawer(drawerId) {
  lastFocusedTrigger = document.activeElement;
  closeAllDrawers();
  $("drawer-backdrop").classList.remove("hidden");
  const drawer = $(drawerId);
  drawer.classList.remove("hidden");
  const firstInput = drawer.querySelector("input, select, button");
  if (firstInput) firstInput.focus();
}

function closeAllDrawers() {
  $("drawer-backdrop").classList.add("hidden");
  document.querySelectorAll(".drawer").forEach(d => d.classList.add("hidden"));
  if (typeof syncUploadMiniPill === "function") syncUploadMiniPill();
  if (lastFocusedTrigger) lastFocusedTrigger.focus();
}

function openConfirmDialog({ title, desc, confirmLabel, onConfirm }) {
  lastFocusedTrigger = document.activeElement;
  $("confirm-title").textContent = title;
  $("confirm-desc").textContent = desc;
  $("confirm-ok-btn").textContent = confirmLabel || "Confirm";
  confirmCallback = onConfirm;

  $("modal-backdrop").classList.remove("hidden");
  $("confirm-dialog").classList.remove("hidden");
  $("confirm-cancel-btn").focus();
}

function closeAllModals() {
  $("modal-backdrop").classList.add("hidden");
  $("confirm-dialog").classList.add("hidden");
  $("token-modal").classList.add("hidden");
  $("rename-dialog").classList.add("hidden");
  $("props-dialog").classList.add("hidden");
  confirmCallback = null;
  if (lastFocusedTrigger) lastFocusedTrigger.focus();
}

document.querySelectorAll("[data-close-drawer]").forEach(btn => {
  btn.addEventListener("click", closeAllDrawers);
});
$("drawer-backdrop").addEventListener("click", closeAllDrawers);
$("confirm-cancel-btn").addEventListener("click", closeAllModals);
$("modal-backdrop").addEventListener("click", closeAllModals);

$("confirm-ok-btn").addEventListener("click", async () => {
  const fn = confirmCallback;
  closeAllModals();
  if (fn) {
    try {
      await fn();
    } catch (err) {
      showToast(err.message, true);
    }
  }
});