// ==========================================
// BOOT, AUTH, ROUTER & GLOBAL SHELL ENTRYPOINT
// ==========================================
const ROUTES = {
  "ask":             { view: "view-ask",             crumbs: [["DocSecure", "#/ask"], ["Ask AI"]] },
  "vault":           { view: "view-vault",           crumbs: [["DocSecure", "#/ask"], ["Files"]] },
  "profile":         { view: "view-profile",         crumbs: [["DocSecure", "#/ask"], ["Profile"]] },
  "admin/overview":  { view: "view-admin-overview",  admin: true, crumbs: [["DocSecure", "#/ask"], ["Overview"]] },
  "admin/documents": { view: "view-admin-documents", admin: true, crumbs: [["DocSecure", "#/ask"], ["Registry"]] },
  "admin/users":     { view: "view-admin-users",     admin: true, crumbs: [["DocSecure", "#/ask"], ["Users"]] },
  "admin/audit":     { view: "view-admin-audit",     admin: true, crumbs: [["DocSecure", "#/ask"], ["Audit Log"]] },
};

function currentRoute() {
  const key = location.hash.replace(/^#\//, "") || "ask";
  return ROUTES[key] ? key : "ask";
}

function playProgressLoader(durationMs, steps) {
  return new Promise((resolve) => {
    $("auth-screen").classList.add("hidden");
    $("app-shell").classList.add("hidden");
    $("boot-screen").classList.remove("hidden");
    $("boot-screen").classList.remove("fading-out");

    const bar = $("boot-progress-fill");
    const stepLbl = $("boot-step-label");
    bar.style.width = "0%";

    const start = performance.now();
    const tick = (now) => {
      const elapsed = now - start;
      const pct = Math.min(100, (elapsed / durationMs) * 100);
      bar.style.width = `${pct.toFixed(1)}%`;

      const idx = Math.min(steps.length - 1, Math.floor((pct / 100) * steps.length));
      stepLbl.textContent = steps[idx];

      if (pct < 100) {
        requestAnimationFrame(tick);
      } else {
        setTimeout(resolve, 140);
      }
    };
    requestAnimationFrame(tick);
  });
}

async function initAppBoot() {
  const alreadyBooted = sessionStorage.getItem(BOOT_FLAG_KEY) === "1";
  const duration = alreadyBooted ? 900 : 4500;
  await playProgressLoader(duration, [
    "Initializing DocSecure kernel...",
    "Mounting zero-trust security perimeter...",
    "Preparing cryptographic token gateway...",
    "Ready for authentication",
  ]);
  sessionStorage.setItem(BOOT_FLAG_KEY, "1");
  $("boot-screen").classList.add("fading-out");
  setTimeout(() => {
    $("boot-screen").classList.add("hidden");
    $("auth-screen").classList.remove("hidden");
    $("sat-input").focus();
  }, 220);
}

async function runSessionLoader(userProfile, isRefresh = false) {
  const minDuration = isRefresh ? 1100 : 2000;
  const loaderPromise = playProgressLoader(minDuration, [
    "Verifying Secure Access Token...",
    "Resolving RBAC & department ACL claims...",
    "Syncing authorized files...",
    "Launching workspace...",
  ]);
  await Promise.all([loaderPromise, loadAuthorizedDocuments()]);
  $("boot-screen").classList.add("fading-out");
  setTimeout(() => {
    $("boot-screen").classList.add("hidden");
    enterWorkspace(userProfile);
  }, 220);
}

function enterWorkspace(user) {
  currentUser = user;
  $("app-shell").classList.remove("hidden");

  const isAdmin = user.role === "admin";
  const displayName = isAdmin ? "Admin" : (user.name || "Employee");
  const initials = isAdmin
    ? "AD"
    : displayName.split(" ").map(w => w[0]).join("").slice(0, 2).toUpperCase();

  $("topbar-avatar").textContent = initials;
  $("topbar-user-name").textContent = displayName;
  $("pop-full-name").textContent = displayName;
  $("pop-emp-id").textContent = user.emp_id;
  $("pop-meta-line").textContent = `${user.role.toUpperCase()} · ${user.department || "General"}`;
  $("pop-email-line").textContent = user.email || "";
  if ($("local-model-sub") && user.local_model) {
    $("local-model-sub").textContent = user.local_model;
  }

  if (isAdmin) {
    $("nav-files-link").classList.add("hidden");
    $("admin-nav-group").classList.remove("hidden");
  } else {
    $("nav-files-link").classList.remove("hidden");
    $("admin-nav-group").classList.add("hidden");
  }

  applyModeUI(queryMode);
  navigate(currentRoute());
}

function signOut(toastMsg = "Signed out") {
  if (activeUploadJob && activeUploadJob.status === "processing") {
    closeProfilePopover();
    showToast("Document indexing is currently in progress. Please wait for it to finish before signing out.", true);
    return;
  }
  satToken = "";
  currentUser = null;
  sessionStorage.removeItem(STORAGE_KEY);
  closeProfilePopover();
  closeAllDrawers();
  closeAllModals();
  $("app-shell").classList.add("hidden");
  $("sat-input").value = "";
  $("auth-screen").classList.remove("hidden");
  $("sat-input").focus();
  showToast(toastMsg);
}

$("login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const token = $("sat-input").value.trim();
  const errBox = $("auth-error");
  const btn = $("login-btn");
  errBox.classList.add("hidden");

  if (!token) return;
  btn.disabled = true;
  try {
    satToken = token;
    const res = await apiFetch("/me");
    const user = await res.json();
    sessionStorage.setItem(STORAGE_KEY, token);
    await runSessionLoader(user, false);
  } catch (err) {
    satToken = "";
    sessionStorage.removeItem(STORAGE_KEY);
    errBox.textContent = err.message || "Invalid Secure Access Token.";
    errBox.classList.remove("hidden");
  } finally {
    btn.disabled = false;
  }
});

$("pop-signout-btn").addEventListener("click", () => signOut());

// ==========================================
// PROFILE POPOVER & MOBILE SIDEBAR
// ==========================================
function closeProfilePopover() {
  $("profile-popover").classList.add("hidden");
  $("profile-trigger-btn").setAttribute("aria-expanded", "false");
}

$("profile-trigger-btn").addEventListener("click", (e) => {
  e.stopPropagation();
  const pop = $("profile-popover");
  const isHidden = pop.classList.contains("hidden");
  if (isHidden) {
    pop.classList.remove("hidden");
    $("profile-trigger-btn").setAttribute("aria-expanded", "true");
  } else {
    closeProfilePopover();
  }
});

$("pop-profile-link").addEventListener("click", () => closeProfilePopover());

document.addEventListener("click", (e) => {
  if (!$("profile-menu-wrap").contains(e.target)) {
    closeProfilePopover();
  }
});

$("mobile-menu-btn").addEventListener("click", () => {
  $("sidebar").classList.add("open");
  $("sidebar-backdrop").classList.remove("hidden");
});

$("sidebar-backdrop").addEventListener("click", () => {
  $("sidebar").classList.remove("open");
  $("sidebar-backdrop").classList.add("hidden");
});

// ==========================================
// HASH ROUTER & BREADCRUMB
// ==========================================
function renderBreadcrumb(crumbs) {
  const list = $("breadcrumb-list");
  list.innerHTML = crumbs.map((c, idx) => {
    const isLast = idx === crumbs.length - 1;
    const sep = idx > 0 ? `<span class="crumb-sep">/</span>` : "";
    if (isLast) {
      return `<li>${sep}<span class="crumb-current" aria-current="page">${escapeHtml(c[0])}</span></li>`;
    }
    const resetAttr = c[2] ? ` data-crumb-reset="ask"` : "";
    return `<li>${sep}<a href="${c[1]}" class="crumb-link"${resetAttr}>${escapeHtml(c[0])}</a></li>`;
  }).join("");

  list.querySelectorAll("[data-crumb-reset='ask']").forEach(a => {
    a.addEventListener("click", (e) => {
      if (currentRoute() === "ask") {
        e.preventDefault();
        openChatsHome();
      }
    });
  });
}

function navigate(routeKey) {
  if (!currentUser) return;
  if (routeKey === "vault" && currentUser.role === "admin") {
    location.hash = "#/admin/documents";
    return;
  }
  const cfg = ROUTES[routeKey] || ROUTES["ask"];

  if (cfg.admin && currentUser.role !== "admin") {
    showToast("Administrator access is required.", true);
    location.hash = "#/ask";
    return;
  }

  $("sidebar").classList.remove("open");
  $("sidebar-backdrop").classList.add("hidden");

  document.querySelectorAll(".view-section").forEach(sec => sec.classList.add("hidden"));
  const activeSection = $(cfg.view);
  if (activeSection) {
    activeSection.classList.remove("hidden");
    const heading = activeSection.querySelector(".page-title");
    if (heading) heading.focus({ preventScroll: true });
  }

  const navItems = document.querySelectorAll(".nav-item");
  let matchedNav = null;
  navItems.forEach(item => {
    const isMatch = item.dataset.route === routeKey;
    item.classList.toggle("active", isMatch);
    if (isMatch) {
      item.setAttribute("aria-current", "page");
      matchedNav = item;
    } else {
      item.removeAttribute("aria-current");
    }
  });

  syncSidebarPill(matchedNav);
  renderBreadcrumb(cfg.crumbs);

  if (routeKey === "ask") {
    openChatsHome();
  } else if (routeKey === "vault") {
    loadAuthorizedDocuments();
    requestAnimationFrame(() => {
      const activeTab = document.querySelector("#vault-format-tabs .filter-tab.active");
      positionSegmentedPill("vault-format-tabs", "vault-tab-pill", activeTab);
    });
  } else if (routeKey === "profile") {
    renderProfilePage();
  } else if (routeKey === "admin/overview") {
    loadAdminOverview();
  } else if (routeKey === "admin/documents") {
    loadAdminRegistry();
    requestAnimationFrame(() => {
      const activeTab = document.querySelector("#registry-format-tabs .filter-tab.active");
      positionSegmentedPill("registry-format-tabs", "registry-tab-pill", activeTab);
    });
  } else if (routeKey === "admin/users") {
    loadAdminUsers();
  } else if (routeKey === "admin/audit") {
    loadAdminAudit();
    requestAnimationFrame(() => {
      const activeTab = document.querySelector("#audit-status-tabs .filter-tab.active");
      positionSegmentedPill("audit-status-tabs", "audit-tab-pill", activeTab);
    });
  }
}

// ==========================================
// SIDEBAR COLLAPSE & GLOBAL LISTENERS
// ==========================================
const SIDEBAR_COLLAPSED_KEY = "docsecure_sidebar_collapsed";

function syncSidebarPill(el) {
  const pill = $("nav-active-pill");
  if (!pill) return;
  if (!el) {
    pill.style.opacity = "0";
    return;
  }
  requestAnimationFrame(() => positionSidebarPill(el));
}

function setSidebarCollapsed(collapsed) {
  $("sidebar").classList.toggle("collapsed", collapsed);
  $("sidebar-toggle-btn").setAttribute("aria-expanded", String(!collapsed));
  localStorage.setItem(SIDEBAR_COLLAPSED_KEY, collapsed ? "1" : "0");
  syncSidebarPill(document.querySelector(".nav-item.active"));
}

$("sidebar-toggle-btn").addEventListener("click", () => {
  setSidebarCollapsed(!$("sidebar").classList.contains("collapsed"));
});

document.addEventListener("keydown", (e) => {
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "b" && currentUser) {
    e.preventDefault();
    setSidebarCollapsed(!$("sidebar").classList.contains("collapsed"));
  }
  if (e.key === "Escape") {
    closeComposerMenus();
    closeRowMenu();
    closeProfilePopover();
    closeAllDrawers();
    closeAllModals();
  }
});

window.addEventListener("beforeunload", (e) => {
  if (activeUploadJob && activeUploadJob.status === "processing") {
    e.preventDefault();
  }
});

window.addEventListener("resize", () => syncSidebarPill(document.querySelector(".nav-item.active")));
window.addEventListener("hashchange", () => navigate(currentRoute()));

if (localStorage.getItem(SIDEBAR_COLLAPSED_KEY) === "1") setSidebarCollapsed(true);

// ==========================================
// ENTRY POINT
// ==========================================
if (satToken) {
  apiFetch("/me")
    .then(r => r.json())
    .then(user => runSessionLoader(user, true))
    .catch(() => {
      satToken = "";
      sessionStorage.removeItem(STORAGE_KEY);
      initAppBoot();
    });
} else {
  initAppBoot();
}