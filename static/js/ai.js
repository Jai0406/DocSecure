// ==========================================
// PAGE 1: ASK AI & CHAT HISTORY (#/ask)
// ==========================================
let activeChatId = null;

function applyModeUI(mode) {
  queryMode = mode === "local" ? "local" : "turbo";
  localStorage.setItem(PREF_MODE_KEY, queryMode);
  $("model-btn-label").textContent = queryMode === "local" ? "Local" : "Cloud";
  document.querySelectorAll("#model-menu .menu-option").forEach(opt => {
    opt.classList.toggle("active", opt.dataset.mode === queryMode);
  });
}

function syncScopeChip() {
  const select = $("target-doc-select");
  const docId = select.value;
  const chipBar = $("active-scope-bar");
  if (!docId) {
    chipBar.classList.add("hidden");
    return;
  }
  const doc = authorizedDocs.find(d => d.document_id === docId);
  $("active-scope-name").textContent = doc ? doc.filename : select.options[select.selectedIndex]?.text || "Selected file";
  chipBar.classList.remove("hidden");
}

$("target-doc-select").addEventListener("change", syncScopeChip);
$("clear-scope-chip-btn").addEventListener("click", () => {
  $("target-doc-select").value = "";
  syncScopeChip();
});

function autoResizeTextarea(el) {
  el.style.height = "auto";
  el.style.height = Math.min(240, Math.max(28, el.scrollHeight)) + "px";
}

$("query-textarea").addEventListener("input", (e) => autoResizeTextarea(e.target));
$("query-textarea").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
    e.preventDefault();
    executeQuery();
  }
});

function chatStorageKey() {
  const emp = currentUser?.emp_id || "default";
  return `docsecure_chats_${emp}`;
}

function loadChatSessions() {
  try {
    const raw = localStorage.getItem(chatStorageKey());
    const parsed = raw ? JSON.parse(raw) : [];
    return Array.isArray(parsed) ? parsed : [];
  } catch (_) {
    return [];
  }
}

function saveChatSessions(sessions) {
  try {
    localStorage.setItem(chatStorageKey(), JSON.stringify(sessions.slice(0, 30)));
  } catch (_) {}
}

function buildChatTitle(question) {
  const clean = question.replace(/\s+/g, " ").trim();
  return clean.length > 42 ? `${clean.slice(0, 42)}…` : clean;
}

function formatInlineMarkdown(escapedText) {
  return escapedText
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>");
}

function formatAnswerRichText(raw) {
  const lines = String(raw || "").replace(/\r\n/g, "\n").split("\n");
  const out = [];
  let listType = null;

  const closeList = () => {
    if (listType) {
      out.push(`</${listType}>`);
      listType = null;
    }
  };

  for (const rawLine of lines) {
    const line = rawLine.trim();
    if (!line) {
      closeList();
      continue;
    }

    const ulMatch = line.match(/^[-*•]\s+(.+)$/);
    const olMatch = line.match(/^\d+[.)]\s+(.+)$/);
    const hMatch  = line.match(/^#{1,4}\s+(.+)$/);

    if (ulMatch) {
      if (listType !== "ul") {
        closeList();
        listType = "ul";
        out.push("<ul>");
      }
      out.push(`<li>${formatInlineMarkdown(escapeHtml(ulMatch[1]))}</li>`);
    } else if (olMatch) {
      if (listType !== "ol") {
        closeList();
        listType = "ol";
        out.push("<ol>");
      }
      out.push(`<li>${formatInlineMarkdown(escapeHtml(olMatch[1]))}</li>`);
    } else if (hMatch) {
      closeList();
      out.push(`<h4>${formatInlineMarkdown(escapeHtml(hMatch[1]))}</h4>`);
    } else {
      closeList();
      out.push(`<p>${formatInlineMarkdown(escapeHtml(line))}</p>`);
    }
  }
  closeList();
  return out.join("");
}

function scrollChatToBottom() {
  const thread = $("chat-thread");
  if (thread) thread.scrollTop = thread.scrollHeight;
}

function updateAskBreadcrumb(chatTitle = null) {
  if (currentRoute() !== "ask") return;
  if (chatTitle) {
    renderBreadcrumb([
      ["DocSecure", "#/ask", true],
      ["Ask AI", "#/ask", true],
      [chatTitle],
    ]);
  } else {
    renderBreadcrumb([
      ["DocSecure", "#/ask"],
      ["Ask AI"],
    ]);
  }
}

function formatChatRelativeDate(isoStr) {
  if (!isoStr) return "";
  try {
    const d = new Date(isoStr);
    if (isNaN(d.getTime())) return "";
    const istFmt = new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Kolkata", year: "numeric", month: "2-digit", day: "2-digit" });
    const todayKey = istFmt.format(new Date());
    const yestKey = istFmt.format(new Date(Date.now() - 86400000));
    const targetKey = istFmt.format(d);
    if (targetKey === todayKey) return "Today";
    if (targetKey === yestKey) return "Yesterday";
    return d.toLocaleDateString("en-IN", { timeZone: "Asia/Kolkata", day: "numeric", month: "short" });
  } catch (_) {
    return "";
  }
}

function renderSavedChatsList() {
  const q = ($("chat-history-search")?.value || "").trim().toLowerCase();
  $("chat-search-clear")?.classList.toggle("hidden", !q);

  const allSessions = loadChatSessions();
  $("hub-clear-history-btn")?.classList.toggle("hidden", allSessions.length === 0);

  const sessions = allSessions.filter(s =>
    !q ||
    (s.title || "").toLowerCase().includes(q) ||
    (s.messages || []).some(m => (m.question || "").toLowerCase().includes(q))
  );

  const list = $("chat-sessions-list");
  const emptyEl = $("chat-hub-empty");
  const recentLbl = $("chat-hub-recent-label");
  if (!list || !emptyEl) return;

  if (!sessions.length) {
    list.innerHTML = "";
    list.classList.add("hidden");
    recentLbl?.classList.add("hidden");
    emptyEl.classList.remove("hidden");
    emptyEl.innerHTML = q
      ? `<svg width="42" height="42" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5"><circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/></svg>
         <div class="empty-title">No matching chats found</div>
         <div class="empty-hint">No conversations matched "<strong>${escapeHtml(q)}</strong>".</div>`
      : `<svg width="42" height="42" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/><path d="M12 7l.9 2.6a1 1 0 0 0 .6.6L16 11l-2.5.8a1 1 0 0 0-.6.6L12 15l-.9-2.6a1 1 0 0 0-.6-.6L8 11l2.5-.8a1 1 0 0 0 .6-.6L12 7z"/></svg>
         <div class="empty-title">No recent chats yet</div>
         <div class="empty-hint">Click <strong>New chat</strong> to ask questions across your authorized documents.</div>`;
    return;
  }

  emptyEl.classList.add("hidden");
  list.classList.remove("hidden");
  recentLbl?.classList.remove("hidden");
  list.innerHTML = sessions.map(s => `
    <div class="chat-hub-row" data-open-chat="${escapeHtml(s.id)}">
      <div class="chat-hub-row-title" title="${escapeHtml(s.title)}">${escapeHtml(s.title)}</div>
      <div class="chat-hub-row-right">
        <span class="chat-hub-row-date">${escapeHtml(formatChatRelativeDate(s.updatedAt))}</span>
        <button type="button" class="chat-session-del" data-del-chat="${escapeHtml(s.id)}" title="Delete chat" aria-label="Delete chat">&times;</button>
      </div>
    </div>
  `).join("");

  list.querySelectorAll("[data-open-chat]").forEach(row => {
    row.addEventListener("click", (e) => {
      if (e.target.closest("[data-del-chat]")) return;
      openChatSession(row.dataset.openChat);
    });
  });

  list.querySelectorAll("[data-del-chat]").forEach(btn => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const next = loadChatSessions().filter(s => s.id !== btn.dataset.delChat);
      saveChatSessions(next);
      renderSavedChatsList();
    });
  });
}

function openChatsHome() {
  activeChatId = null;
  const thread = $("chat-thread");
  if (thread) thread.innerHTML = "";
  $("chat-active-view")?.classList.add("hidden");
  $("chat-hub-view")?.classList.remove("hidden");
  if ($("chat-history-search")) $("chat-history-search").value = "";
  renderSavedChatsList();
  updateAskBreadcrumb(null);
}

function startNewChatSession() {
  activeChatId = null;
  const thread = $("chat-thread");
  if (thread) thread.innerHTML = "";
  $("chat-hub-view")?.classList.add("hidden");
  $("chat-active-view")?.classList.remove("hidden");
  updateAskBreadcrumb("New chat");
  setTimeout(() => $("query-textarea")?.focus(), 40);
}

const inFlightChats = new Map(); // chatId -> { question, scopedDocName }

function openChatSession(chatId) {
  const sessions = loadChatSessions();
  const session = sessions.find(s => s.id === chatId);
  if (!session) {
    openChatsHome();
    return;
  }
  activeChatId = session.id;
  const thread = $("chat-thread");
  thread.innerHTML = "";
  $("chat-hub-view")?.classList.add("hidden");
  $("chat-active-view")?.classList.remove("hidden");
  updateAskBreadcrumb(session.title);

  session.messages.forEach(m => {
    appendUserBubble(m.question, m.scopedDocName || "", false);
    if (m.pending) {
      appendAiThinkingBubble();
    } else if (m.error) {
      const errEl = document.createElement("div");
      errEl.className = "chat-msg-ai";
      errEl.innerHTML = `
        <div class="error-panel" role="alert">
          <div class="error-panel-text">${escapeHtml(m.error)}</div>
        </div>
      `;
      thread.appendChild(errEl);
    } else if (m.response) {
      const aiEl = document.createElement("div");
      aiEl.className = "chat-msg-ai";
      thread.appendChild(aiEl);
      populateAiResponse(aiEl, m.response, false);
    }
  });
  scrollChatToBottom();
  setTimeout(() => $("query-textarea")?.focus(), 40);
}

function appendUserBubble(question, scopedDocName, shouldScroll = true) {
  const thread = $("chat-thread");
  const wrap = document.createElement("div");
  wrap.className = "chat-msg-user";
  const senderName = currentUser?.role === "admin" ? "Admin" : (currentUser?.name || "You");
  wrap.innerHTML = `
    <span class="chat-user-label">${escapeHtml(senderName)}</span>
    ${scopedDocName ? `<span class="chat-user-scope">${escapeHtml(scopedDocName)}</span>` : ""}
    <div class="chat-user-bubble">${escapeHtml(question)}</div>
  `;
  thread.appendChild(wrap);
  if (shouldScroll) scrollChatToBottom();
}

function appendAiThinkingBubble() {
  const thread = $("chat-thread");
  const wrap = document.createElement("div");
  wrap.className = "chat-msg-ai";
  wrap.innerHTML = `
    <div class="loading-status-line">
      <span class="spinner-dot"></span>
      <span>Searching your authorized documents…</span>
    </div>
    <div class="skeleton-stack mt-12">
      <div class="skeleton-line w-80"></div>
      <div class="skeleton-line w-90"></div>
      <div class="skeleton-line w-60"></div>
    </div>
  `;
  thread.appendChild(wrap);
  scrollChatToBottom();
  return wrap;
}

function populateAiResponse(aiEl, data, shouldScroll = true) {
  const conf = data.confidence || { label: "low", score: 0 };
  const confText = `${String(conf.label).toUpperCase()} (${Math.min(0.99, Number(conf.score || 0)).toFixed(2)})`;
  const engineText = formatEngineLabel(data.llm);
  const isSovereign = Boolean(data.retrieval_trace && data.retrieval_trace.sovereign_locked);
  const sources = data.sources || [];

  const sourcesHtml = sources.length
    ? `<div class="chat-ai-sources">
        ${sources.map(s => `
          <div class="source-chip">
            <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/></svg>
            <span>${escapeHtml(s.filename)}</span>
            <span class="source-chip-pages">p. ${escapeHtml(s.pages)}</span>
          </div>
        `).join("")}
      </div>`
    : "";

  const latencyText = typeof data.latency_s === "number" ? `${data.latency_s.toFixed(2)}s` : "";
  const savedPct = typeof data.tokens_saved_pct === "number" ? data.tokens_saved_pct : 0;

  aiEl.innerHTML = `
    <div class="chat-ai-header">
      <span class="chat-ai-brand">DocSecure</span>
      <button type="button" class="btn-ghost sm js-copy-msg">Copy</button>
    </div>
    <div class="chat-ai-body">${formatAnswerRichText(data.answer || "")}</div>
    <div class="badges-row chat-ai-meta-row">
      <span class="badge ${escapeHtml(conf.label)}">${escapeHtml(confText)}</span>
      <span class="badge mono">${escapeHtml(engineText)}</span>
      ${latencyText ? `<span class="badge mono">${escapeHtml(latencyText)}</span>` : ""}
      ${savedPct > 0 ? `<span class="badge success mono">${savedPct}% tokens saved</span>` : ""}
      ${isSovereign ? `<span class="badge restricted">Restricted · local</span>` : ""}
    </div>
    ${sourcesHtml}
  `;

  aiEl.querySelector(".js-copy-msg")?.addEventListener("click", () => {
    navigator.clipboard.writeText(data.answer || "");
    showToast("Copied to clipboard");
  });
  if (shouldScroll) scrollChatToBottom();
}

async function executeQuery(retryQuestion = null, retryDocId = null) {
  const isRetry = typeof retryQuestion === "string";
  const inputEl = $("query-textarea");
  const question = isRetry ? retryQuestion : inputEl.value.trim();
  const docId = isRetry ? retryDocId : $("target-doc-select").value;

  if (!question) {
    showToast("Enter a question first", true);
    inputEl.focus();
    return;
  }

  const scopedDoc = docId ? authorizedDocs.find(d => d.document_id === docId) : null;
  const scopedDocName = scopedDoc ? scopedDoc.filename : "";

  if (!isRetry) {
    appendUserBubble(question, scopedDocName);
    inputEl.value = "";
    autoResizeTextarea(inputEl);
  }

  // Create or fetch session & persist pending question immediately
  let sessions = loadChatSessions();
  let session = activeChatId ? sessions.find(s => s.id === activeChatId) : null;
  if (!session) {
    session = {
      id: `chat-${Date.now()}`,
      title: buildChatTitle(question),
      updatedAt: new Date().toISOString(),
      messages: [],
    };
    activeChatId = session.id;
    sessions.unshift(session);
  }
  const targetChatId = session.id;
  const chatTitle = session.title;
  const msgId = `msg-${Date.now()}`;

  session.updatedAt = new Date().toISOString();
  session.messages.push({ id: msgId, question, scopedDocName, pending: true });
  saveChatSessions(sessions);
  updateAskBreadcrumb(chatTitle);

  inFlightChats.set(targetChatId, { question, scopedDocName });
  const btn = $("run-query-btn");
  btn.disabled = true;
  const aiEl = appendAiThinkingBubble();

  const isViewingThisChat = () =>
    currentRoute() === "ask" &&
    activeChatId === targetChatId &&
    !$("chat-active-view")?.classList.contains("hidden");

  const jumpToChat = () => {
    if (currentRoute() !== "ask") {
      location.hash = "#/ask";
      requestAnimationFrame(() => openChatSession(targetChatId));
    } else {
      openChatSession(targetChatId);
    }
  };

  try {
    const res = await apiFetch("/query", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question, doc_id: docId || null, mode: queryMode }),
    });
    const data = await res.json();

    // Update persisted session regardless of current page
    const latestSessions = loadChatSessions();
    const target = latestSessions.find(s => s.id === targetChatId);
    if (target) {
      target.updatedAt = new Date().toISOString();
      const pendingIdx = target.messages.findIndex(m => m.id === msgId);
      const completedMsg = { id: msgId, question, scopedDocName, response: data };
      if (pendingIdx !== -1) target.messages[pendingIdx] = completedMsg;
      else target.messages.push(completedMsg);
      saveChatSessions(latestSessions);
    }

    if (isViewingThisChat()) {
      // If user left and re-opened this chat mid-flight, re-render cleanly; else populate existing node
      if (document.body.contains(aiEl)) {
        populateAiResponse(aiEl, data);
      } else {
        openChatSession(targetChatId);
      }
    } else {
      if (!$("chat-hub-view")?.classList.contains("hidden")) {
        renderSavedChatsList();
      }
      showToast(`Answer ready · ${chatTitle} (Click to open)`, false, {
        duration: 5000,
        onClick: jumpToChat,
      });
    }
  } catch (err) {
    const errMsg = err.message || "Query failed.";
    const latestSessions = loadChatSessions();
    const target = latestSessions.find(s => s.id === targetChatId);
    if (target) {
      const pendingIdx = target.messages.findIndex(m => m.id === msgId);
      const failedMsg = { id: msgId, question, scopedDocName, error: errMsg };
      if (pendingIdx !== -1) target.messages[pendingIdx] = failedMsg;
      saveChatSessions(latestSessions);
    }

    if (isViewingThisChat() && document.body.contains(aiEl)) {
      aiEl.innerHTML = `
        <div class="error-panel" role="alert">
          <div class="error-panel-text">${escapeHtml(errMsg)}</div>
          <button type="button" class="btn-secondary sm js-retry-msg">Try again</button>
        </div>
      `;
      aiEl.querySelector(".js-retry-msg")?.addEventListener("click", () => {
        aiEl.remove();
        executeQuery(question, docId);
      });
      scrollChatToBottom();
    } else {
      showToast(`Query failed · ${chatTitle}`, true, {
        duration: 5000,
        onClick: jumpToChat,
      });
    }
  } finally {
    inFlightChats.delete(targetChatId);
    btn.disabled = false;
    if (isViewingThisChat()) inputEl.focus();
  }
}

$("run-query-btn").addEventListener("click", () => executeQuery());
$("hub-new-chat-btn")?.addEventListener("click", startNewChatSession);
$("hub-clear-history-btn")?.addEventListener("click", () => {
  openConfirmDialog({
    title: "Clear all chat history?",
    desc: "Are you sure you want to permanently delete all saved conversations? This action cannot be undone.",
    confirmLabel: "Clear history",
    onConfirm: () => {
      saveChatSessions([]);
      renderSavedChatsList();
      showToast("Chat history cleared");
    },
  });
});
$("chat-history-search")?.addEventListener("input", renderSavedChatsList);
$("chat-search-clear")?.addEventListener("click", () => {
  $("chat-history-search").value = "";
  renderSavedChatsList();
  $("chat-history-search").focus();
});

// ==========================================
// COMPOSER MENUS ("+" FILE PICKER, MODEL PILL)
// ==========================================
function closeComposerMenus() {
  $("attach-menu").classList.add("hidden");
  $("model-menu").classList.add("hidden");
  $("attach-btn").setAttribute("aria-expanded", "false");
  $("model-btn").setAttribute("aria-expanded", "false");
}

function renderAttachMenu() {
  const q = ($("attach-search").value || "").trim().toLowerCase();
  const currentId = $("target-doc-select").value;
  const files = authorizedDocs.filter(d => !q || (d.filename || "").toLowerCase().includes(q));

  const allRow = q ? "" : `
    <button type="button" class="menu-option ${!currentId ? "active" : ""}" data-doc="">
      <span class="menu-option-title">All my documents</span>
      <span class="menu-option-sub">${authorizedDocs.length} file${authorizedDocs.length === 1 ? "" : "s"}</span>
    </button>`;

  const rows = files.map(d => `
    <button type="button" class="menu-option ${currentId === d.document_id ? "active" : ""}" data-doc="${escapeHtml(d.document_id)}">
      <span class="menu-option-title">${escapeHtml(d.filename)}</span>
      <span class="menu-option-sub">${escapeHtml((d.format || "pdf").toUpperCase())}</span>
    </button>`).join("");

  $("attach-list").innerHTML = allRow + (rows || (q ? `<div class="menu-empty">No files found</div>` : ""));

  $("attach-list").querySelectorAll("[data-doc]").forEach(btn => {
    btn.addEventListener("click", () => {
      $("target-doc-select").value = btn.dataset.doc;
      syncScopeChip();
      closeComposerMenus();
      $("query-textarea").focus();
    });
  });
}

$("attach-btn").addEventListener("click", (e) => {
  e.stopPropagation();
  const wasHidden = $("attach-menu").classList.contains("hidden");
  closeComposerMenus();
  if (wasHidden) {
    $("attach-search").value = "";
    renderAttachMenu();
    $("attach-menu").classList.remove("hidden");
    $("attach-btn").setAttribute("aria-expanded", "true");
    $("attach-search").focus();
  }
});

$("attach-search").addEventListener("input", renderAttachMenu);

$("model-btn").addEventListener("click", (e) => {
  e.stopPropagation();
  const wasHidden = $("model-menu").classList.contains("hidden");
  closeComposerMenus();
  if (wasHidden) {
    $("model-menu").classList.remove("hidden");
    $("model-btn").setAttribute("aria-expanded", "true");
  }
});

$("model-menu").querySelectorAll(".menu-option").forEach(opt => {
  opt.addEventListener("click", () => {
    applyModeUI(opt.dataset.mode);
    closeComposerMenus();
    $("query-textarea").focus();
  });
});

document.addEventListener("click", (e) => {
  if (!e.target.closest(".menu-anchor")) closeComposerMenus();
});