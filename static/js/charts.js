window.DocSecureCharts = (() => {
  const instances = {};

  function getCanvas(id) {
    const wrap = document.getElementById(id);
    if (!wrap) return null;
    let canvas = wrap.querySelector("canvas");
    if (!canvas) {
      canvas = document.createElement("canvas");
      wrap.appendChild(canvas);
    }
    return canvas;
  }

  function renderChart(id, config) {
    const canvas = getCanvas(id);
    if (!canvas || typeof Chart === "undefined") return;
    if (instances[id]) {
      instances[id].destroy();
    }
    Chart.defaults.color = "#94a3b8";
    Chart.defaults.font.family = "'Inter', sans-serif";
    instances[id] = new Chart(canvas, config);
  }

  function formatKey(d) {
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
  }

  function buildCustomDateRows(allDailyRows, dateRange) {
    const startStr = dateRange[0];
    const endStr = dateRange[1] || dateRange[0];
    const map = new Map((allDailyRows || []).map(r => [r.date, r.queries || 0]));

    const [sy, sm, sd] = startStr.split("-").map(Number);
    const [ey, em, ed] = endStr.split("-").map(Number);
    const start = new Date(sy, sm - 1, sd);
    const end = new Date(ey, em - 1, ed);
    const totalDays = Math.max(1, Math.round((end - start) / 86400000) + 1);

    // 1) <= 35 days: Daily points
    if (totalDays <= 35) {
      const rows = [];
      for (let d = new Date(start); d <= end; d.setDate(d.getDate() + 1)) {
        const key = formatKey(d);
        const lbl = d.toLocaleDateString("en-IN", { day: "numeric", month: "short" });
        rows.push({ date: key, label: lbl, queries: map.get(key) || 0 });
      }
      return rows;
    }

    // 2) 36 - 120 days: Weekly buckets (7-day sums)
    if (totalDays <= 120) {
      const rows = [];
      let cursor = new Date(start);
      while (cursor <= end) {
        const wStart = new Date(cursor);
        const wEnd = new Date(cursor);
        wEnd.setDate(wEnd.getDate() + 6);
        if (wEnd > end) wEnd.setTime(end.getTime());

        let sum = 0;
        for (let d = new Date(wStart); d <= wEnd; d.setDate(d.getDate() + 1)) {
          sum += map.get(formatKey(d)) || 0;
        }
        const sLbl = wStart.toLocaleDateString("en-IN", { day: "numeric", month: "short" });
        const eLbl = wEnd.toLocaleDateString("en-IN", { day: "numeric", month: "short" });
        rows.push({
          date: `${formatKey(wStart)} → ${formatKey(wEnd)}`,
          label: sLbl,
          tooltipTitle: `${sLbl} – ${eLbl}`,
          queries: sum,
        });
        cursor.setDate(cursor.getDate() + 7);
      }
      return rows;
    }

    // 3) > 120 days (e.g., 1 Jan to 8 Dec): Monthly buckets
    const monthBuckets = new Map();
    for (let d = new Date(start); d <= end; d.setDate(d.getDate() + 1)) {
      const mKey = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`;
      if (!monthBuckets.has(mKey)) {
        const lbl = d.toLocaleDateString("en-IN", { month: "short", year: "2-digit" });
        const fullLbl = d.toLocaleDateString("en-IN", { month: "long", year: "numeric" });
        monthBuckets.set(mKey, { date: mKey, label: lbl, tooltipTitle: fullLbl, queries: 0 });
      }
      monthBuckets.get(mKey).queries += map.get(formatKey(d)) || 0;
    }
    return Array.from(monthBuckets.values());
  }

  function renderAnalytics(data, granularity = "daily", dateRange = []) {
    renderTrendView(data, granularity, dateRange);
    renderDocTypes(data.doc_types || []);
    renderDepartments(data.department_queries || []);
    renderStorage(data.storage || { used_mb: 0, free_mb: 500, quota_mb: 500 });
    renderOverhead(data.overhead || { cache_tokens: 0, pruned_tokens: 0, llm_tokens: 0, saved_tokens: 0, raw_tokens: 0, reduction_pct: 0 });
  }

  function renderTrendView(data, granularity = "daily", dateRange = []) {
    let rows = [];
    let isBar = false;
    let slantLabels = false;

    if (granularity === "weekly") {
      rows = data.weekly_trend || [];
      isBar = true;
    } else if (granularity === "monthly") {
      rows = data.monthly_trend || [];
      isBar = false;
    } else if (granularity === "custom" && dateRange && dateRange.length > 0) {
      rows = buildCustomDateRows(data.daily_trend || [], dateRange);
      isBar = false;
      slantLabels = rows.length > 14;
    } else {
      rows = data.current_month_trend || data.daily_trend || [];
      isBar = false;
      slantLabels = true;
    }

    const xLabels = rows.map(r => r.label || r.date);
    const yValues = rows.map(r => r.queries || 0);
    const maxVal = yValues.length ? Math.max(...yValues) : 0;

    const dataset = isBar
      ? {
          label: "Queries",
          data: yValues,
          backgroundColor: "#3b82f6",
          hoverBackgroundColor: "#60a5fa",
          borderRadius: 6,
          maxBarThickness: 44,
        }
      : {
          label: "Queries",
          data: yValues,
          borderColor: "#60a5fa",
          backgroundColor: "rgba(96, 165, 250, 0.16)",
          borderWidth: 2.5,
          pointRadius: rows.length > 24 ? 2.5 : 3.5,
          pointHoverRadius: 6,
          pointBackgroundColor: "#0f172a",
          pointBorderColor: "#60a5fa",
          pointBorderWidth: 2,
          tension: 0.32,
          fill: true,
        };

    renderChart("chart-trend", {
      type: isBar ? "bar" : "line",
      data: { labels: xLabels, datasets: [dataset] },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        layout: { padding: { top: 8, right: 12, bottom: 4, left: 4 } },
        interaction: { mode: "index", intersect: false },
        plugins: {
          legend: { display: false },
          tooltip: {
            backgroundColor: "rgba(10, 14, 34, 0.96)",
            borderColor: "rgba(255, 255, 255, 0.22)",
            borderWidth: 1,
            titleColor: "#93c5fd",
            bodyColor: "#ffffff",
            callbacks: {
              title: (items) => {
                const idx = items[0]?.dataIndex ?? 0;
                const row = rows[idx];
                if (!row) return xLabels[idx];
                if (row.tooltipTitle) return row.tooltipTitle;
                return row.date ? `${xLabels[idx]} (${row.date})` : xLabels[idx];
              },
            },
          },
        },
        scales: {
          x: {
            grid: { display: false },
            ticks: {
              autoSkip: rows.length > 16,
              maxTicksLimit: 16,
              maxRotation: slantLabels ? 45 : 0,
              minRotation: slantLabels ? 45 : 0,
              font: { size: 11 },
            },
          },
          y: {
            grid: { color: "rgba(255,255,255,0.06)" },
            beginAtZero: true,
            grace: "15%",
            ...(maxVal === 0 ? { suggestedMax: 5 } : {}),
            ticks: { precision: 0, maxTicksLimit: 7 },
          },
        },
      },
    });
  }

  function renderDocTypes(rows) {
    const allFormats = ["PDF", "DOCX", "CSV", "JSON"];
    const colors = ["#3b82f6", "#8b5cf6", "#10b981", "#f59e0b"];
    const map = new Map(rows.map(r => [String(r.type || "").toUpperCase(), r.count || 0]));
    const counts = allFormats.map(fmt => map.get(fmt) || 0);
    const total = counts.reduce((a, b) => a + b, 0);

    renderChart("chart-doc-types", {
      type: "doughnut",
      data: {
        labels: allFormats,
        datasets: [{
          data: counts,
          backgroundColor: colors,
          borderColor: "#0d1226",
          borderWidth: 2,
          hoverOffset: 6,
        }],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        layout: { padding: { top: 10, bottom: 10, left: 16, right: 24 } },
        cutout: "66%",
        plugins: {
          legend: {
            position: "right",
            labels: {
              color: "#e2e8f0",
              usePointStyle: true,
              padding: 18,
              generateLabels: (chart) => {
                const ds = chart.data.datasets[0];
                return chart.data.labels.map((lbl, i) => {
                  const val = ds.data[i] || 0;
                  const pct = total > 0 ? Math.round((val / total) * 100) : 0;
                  return {
                    text: `${lbl} — ${val} (${pct}%)`,
                    fillStyle: ds.backgroundColor[i],
                    strokeStyle: ds.backgroundColor[i],
                    fontColor: "#e2e8f0",
                    pointStyle: "circle",
                    index: i,
                  };
                });
              },
            },
          },
          tooltip: {
            backgroundColor: "rgba(10, 14, 34, 0.96)",
            borderColor: "rgba(255, 255, 255, 0.22)",
            borderWidth: 1,
            callbacks: {
              label: (ctx) => {
                const val = ctx.raw || 0;
                const pct = total > 0 ? Math.round((val / total) * 100) : 0;
                return ` ${ctx.label}: ${val} files (${pct}%)`;
              },
            },
          },
        },
      },
    });
  }

  function renderDepartments(rows) {
    const labels = rows.length ? rows.map(r => r.department || "General") : ["No departments"];
    const values = rows.length ? rows.map(r => r.count || 0) : [0];
    const maxDeptVal = values.length ? Math.max(...values) : 0;
    const palette = ["#3b82f6", "#8b5cf6", "#10b981", "#06b6d4", "#f59e0b", "#ec4899", "#6366f1", "#14b8a6", "#f43f5e"];

    renderChart("chart-departments", {
      type: "bar",
      data: {
        labels,
        datasets: [{
          label: "Queries",
          data: values,
          backgroundColor: values.map((v, i) => (v > 0 ? palette[i % palette.length] : "rgba(148, 163, 184, 0.18)")),
          borderRadius: 6,
          maxBarThickness: 42,
        }],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        layout: { padding: { top: 8, right: 12, bottom: 4, left: 4 } },
        plugins: {
          legend: { display: false },
          tooltip: {
            backgroundColor: "rgba(10, 14, 34, 0.96)",
            borderColor: "rgba(255, 255, 255, 0.22)",
            borderWidth: 1,
          },
        },
        scales: {
          x: {
            grid: { display: false },
            ticks: {
              autoSkip: false,
              maxRotation: 25,
              minRotation: 0,
              color: "#e2e8f0",
              font: { size: 11.5 },
            },
          },
          y: {
            grid: { color: "rgba(255,255,255,0.06)" },
            beginAtZero: true,
            grace: "15%",
            ...(maxDeptVal === 0 ? { suggestedMax: 5 } : {}),
            ticks: { precision: 0, maxTicksLimit: 7 },
          },
        },
      },
    });
  }

  function renderStorage(storage) {
    const used = Number(storage.used_mb || 0);
    const free = Number(storage.free_mb || 0);
    const quota = Number(storage.quota_mb || (used + free) || 500);
    const usedPct = quota > 0 ? ((used / quota) * 100).toFixed(1) : "0.0";
    const freePct = (100 - Number(usedPct)).toFixed(1);

    const subEl = document.getElementById("storage-sub-text");
    if (subEl) {
      subEl.textContent = `${used.toFixed(2)} MB occupied of ${quota.toFixed(0)} MB (${free.toFixed(2)} MB available)`;
    }

    renderChart("chart-storage", {
      type: "doughnut",
      data: {
        labels: [
          `Occupied (${used.toFixed(2)} MB · ${usedPct}%)`,
          `Available (${free.toFixed(2)} MB · ${freePct}%)`,
        ],
        datasets: [{
          data: [used, free],
          backgroundColor: ["#3b82f6", "rgba(148, 163, 184, 0.22)"],
          borderColor: "#0d1226",
          borderWidth: 2,
          hoverOffset: 6,
        }],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        layout: { padding: { top: 10, bottom: 10, left: 16, right: 24 } },
        cutout: "68%",
        plugins: {
          legend: {
            position: "right",
            labels: {
              color: "#e2e8f0",
              usePointStyle: true,
              padding: 18,
              font: { size: 12.5 },
            },
          },
          tooltip: {
            backgroundColor: "rgba(10, 14, 34, 0.96)",
            borderColor: "rgba(255, 255, 255, 0.22)",
            borderWidth: 1,
            callbacks: {
              label: (ctx) => ` ${ctx.label}`,
            },
          },
        },
      },
    });
  }

  function renderOverhead(ov) {
    const cacheTok  = Number(ov.cache_tokens || 0);
    const prunedTok = Number(ov.pruned_tokens || 0);
    const llmTok    = Number(ov.llm_tokens || 0);
    const savedTok  = Number(ov.saved_tokens || (cacheTok + prunedTok));
    const rawTok    = Number(ov.raw_tokens || (savedTok + llmTok));
    const pct       = rawTok > 0 ? ((savedTok / rawTok) * 100).toFixed(1) : "0.0";

    const subEl = document.getElementById("overhead-sub-text");
    if (subEl) {
      subEl.textContent = rawTok > 0
        ? `${savedTok.toLocaleString("en-IN")} tokens saved of ${rawTok.toLocaleString("en-IN")} raw context (${pct}% reduction via Cache & Pruning)`
        : "No queries recorded yet — run a query in Ask AI to track token savings";
    }

    const slices = [
      { label: "Cache",   val: cacheTok,  color: "#10b981" },
      { label: "Pruning", val: prunedTok, color: "#8b5cf6" },
      { label: "LLM",     val: llmTok,    color: "#3b82f6" },
    ];

    renderChart("chart-overhead", {
      type: "doughnut",
      data: {
        labels: slices.map(s => s.label),
        datasets: [{
          data: slices.map(s => s.val),
          backgroundColor: slices.map(s => s.color),
          borderColor: "#0d1226",
          borderWidth: 2,
          hoverOffset: 6,
        }],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        layout: { padding: { top: 10, bottom: 10, left: 16, right: 24 } },
        cutout: "68%",
        plugins: {
          legend: {
            position: "right",
            labels: {
              color: "#e2e8f0",
              usePointStyle: true,
              padding: 18,
              font: { size: 12.5 },
              generateLabels: (chart) => {
                const ds = chart.data.datasets[0];
                return chart.data.labels.map((lbl, i) => {
                  const val = ds.data[i] || 0;
                  const share = rawTok > 0 ? Math.round((val / rawTok) * 100) : 0;
                  return {
                    text: `${lbl} — ${val.toLocaleString("en-IN")} tokens (${share}%)`,
                    fillStyle: ds.backgroundColor[i],
                    strokeStyle: ds.backgroundColor[i],
                    fontColor: "#e2e8f0",
                    pointStyle: "circle",
                    index: i,
                  };
                });
              },
            },
          },
          tooltip: {
            backgroundColor: "rgba(10, 14, 34, 0.96)",
            borderColor: "rgba(255, 255, 255, 0.22)",
            borderWidth: 1,
            callbacks: {
              label: (ctx) => {
                const val = Number(ctx.raw || 0);
                const share = rawTok > 0 ? ((val / rawTok) * 100).toFixed(1) : "0.0";
                return ` ${ctx.label}: ${val.toLocaleString("en-IN")} tokens (${share}%)`;
              },
            },
          },
        },
      },
    });
  }

  function resizeAll() {
    Object.values(instances).forEach(ch => {
      if (ch && typeof ch.resize === "function") ch.resize();
    });
  }

  window.addEventListener("resize", resizeAll);

  return { renderAnalytics, renderTrendView, renderDocTypes, renderDepartments, renderStorage, renderOverhead, resizeAll };
})();