const bridge = window.AstrBotPluginView;

if (!bridge) {
  document.body.textContent = "AstrBot plugin bridge is unavailable.";
} else {
  const $ = (id) => document.getElementById(id);

  const state = {
    page: 1,
    pageSize: 20,
    persona: null,
    status: null,
    overview: null,
    records: null,
    health: null,
    loading: false,
    syncing: false,
    healthLoading: false,
    noticeTimer: null,
  };

  function t(key, fallback = key) {
    return bridge.t(`views.memory-console.${key}`, fallback);
  }

  function fmt(key, values, fallback = key) {
    let text = t(key, fallback);
    for (const [name, value] of Object.entries(values || {})) {
      text = text.split(`{${name}}`).join(String(value));
    }
    return text;
  }

  function setText(id, value) {
    const element = $(id);
    if (element) {
      element.textContent = value;
    }
  }

  function statusKey(status) {
    return { 0: "pending", 1: "enqueued", 2: "done" }[status] || null;
  }

  function statusLabel(status) {
    const key = statusKey(status);
    return key ? t(`recent.status_${key}`, String(status)) : String(status);
  }

  function formatTime(value) {
    if (!value) {
      return "—";
    }
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) {
      return value;
    }
    try {
      return new Intl.DateTimeFormat(bridge.getLocale() || undefined, {
        year: "numeric",
        month: "2-digit",
        day: "2-digit",
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
        hour12: false,
      }).format(date);
    } catch {
      return date.toLocaleString();
    }
  }

  function makeElement(tag, className, text) {
    const element = document.createElement(tag);
    if (className) {
      element.className = className;
    }
    if (text !== undefined && text !== null) {
      element.textContent = text;
    }
    return element;
  }

  function applyTranslations() {
    document.documentElement.lang = bridge.getLocale() || "zh-CN";
    document.title = t("title", "Memory Console");
    setText("hero-eyebrow", t("eyebrow", "Hindsight Memory"));
    setText("hero-title", t("heading", "Memory Console"));
    setText("hero-subtitle", t("subtitle", ""));

    setText("health-title", t("health.title", "Hindsight connection"));
    setText("health-label", t("health.test", "Test connection"));
    setText("bank-title", t("bank.title", "Active memory bank"));
    setText("batch-label", t("bank.batch", "Batch char limit"));
    setText("recall-label", t("bank.recall_quantity", "Recall item cap"));
    setText("tokens-label", t("bank.recall_tokens", "Recall token budget"));
    setText("daily-label", t("bank.daily", "Daily catch-up"));
    setText("records-title", t("records.title", "Local records"));
    setText("records-pending-label", t("records.pending", "Pending"));
    setText("records-enqueued-label", t("records.enqueued", "Enqueued"));
    setText("records-done-label", t("records.done", "Confirmed"));
    setText("operations-title", t("operations.title", "In-flight sync batches"));
    setText("operations-hint", t("operations.hint", ""));
    setText("personas-title", t("personas.title", "AI memory partitions"));
    setText("personas-subtitle", t("personas.subtitle", ""));
    setText("recent-title", t("recent.title", "Recent records"));
    setText("recent-subtitle", t("recent.subtitle", ""));
    setText("filter-persona-label", t("recent.filter_persona", "AI"));
    setText("filter-status-label", t("recent.filter_status", "Delivery status"));
    setText("col-time", t("table.time", "Time"));
    setText("col-ai", t("table.ai", "AI"));
    setText("col-role", t("table.role", "Role"));
    setText("col-speaker", t("table.speaker", "Speaker"));
    setText("col-content", t("table.content", "Content"));
    setText("col-status", t("table.status", "Status"));
    setText("prev-btn", t("pagination.prev", "Previous"));
    setText("next-btn", t("pagination.next", "Next"));
    setText("notice-close", "×");
    $("notice-close").setAttribute("aria-label", t("notice.close", "Dismiss"));

    renderHealth();
    if (state.overview) {
      renderOverview();
      populatePersonaFilter();
    }
    renderRecords();
  }

  function renderHealth() {
    const pill = $("health-pill");
    pill.className = "pill";
    if (state.healthLoading) {
      pill.classList.add("is-loading");
      setText("health-pill", t("health.loading", "Checking"));
      setText("health-summary", "—");
      setText("health-latency", "");
      return;
    }
    if (!state.health) {
      setText("health-pill", t("health.unknown", "Not checked"));
      setText("health-summary", "—");
      setText("health-latency", "");
      return;
    }
    if (state.health.ok) {
      pill.classList.add("is-ok");
      setText("health-pill", t("health.ok", "Healthy"));
      setText("health-summary", t("health.summary_ok", "Memory service is responding normally"));
      setText(
        "health-latency",
        state.health.latency_ms == null
          ? ""
          : fmt("health.latency", { ms: state.health.latency_ms }),
      );
    } else {
      pill.classList.add("is-error");
      setText("health-pill", t("health.error", "Unreachable"));
      setText(
        "health-summary",
        state.health.error || t("health.summary_error", "Memory service is unreachable"),
      );
      setText("health-latency", "");
    }
  }

  function renderOverview() {
    const data = state.overview;
    if (!data) {
      return;
    }
    const server = data.server || {};
    const settings = data.settings || {};
    const totals = data.totals || {};
    const operations = data.operations || {};

    setText("bank-id", server.bank_id || "—");
    $("bank-id").title = server.bank_id || "";
    setText(
      "token-state",
      server.token_configured
        ? t("bank.token_on", "Token configured")
        : t("bank.token_off", "No token"),
    );
    setText("batch-chars", String(settings.batch_chars ?? "—"));
    setText("recall-quantity", String(settings.recall_quantity ?? "—"));
    setText("recall-tokens", String(settings.recall_max_tokens ?? "—"));
    setText("daily-time", settings.daily_time || "—");

    setText("records-total", String(totals.total ?? 0));
    setText("records-pending", String(totals.pending ?? 0));
    setText("records-enqueued", String(totals.enqueued ?? 0));
    setText("records-done", String(totals.done ?? 0));

    setText("operations-pending", String(operations.pending ?? 0));
    setText(
      "operations-copy",
      fmt("operations.copy", {
        pending: operations.pending ?? 0,
        failed: operations.failed ?? 0,
      }),
    );

    const personas = data.personas || [];
    setText("personas-count", fmt("personas.count", { count: personas.length }));
    renderPersonas(personas);
    renderGenerated();
  }

  function renderPersonas(personas) {
    const container = $("personas-list");
    container.replaceChildren();
    if (!personas.length) {
      container.append(makeElement("div", "empty-state", t("personas.empty", "No conversations yet.")));
      return;
    }
    for (const persona of personas) {
      const card = makeElement("article", "persona-card");
      const top = makeElement("div", "persona-top");
      const displayName = persona.persona_name || persona.persona_id || t("personas.unknown", "Unidentified persona");
      const avatar = makeElement(
        "span",
        "persona-avatar",
        Array.from(displayName)[0] || "?",
      );
      const titleWrap = makeElement("div");
      titleWrap.style.minWidth = "0";
      titleWrap.append(
        makeElement("p", "persona-name", displayName),
        makeElement("p", "persona-id", persona.persona_id || "—"),
      );
      top.append(avatar, titleWrap);

      const count = makeElement("div", "persona-count");
      count.append(
        makeElement("strong", "", String(persona.total ?? 0)),
        makeElement("span", "", t("personas.records_unit", "records")),
      );

      const meta = makeElement("div", "persona-meta");
      for (const key of ["pending", "enqueued", "done"]) {
        if ((persona[key] ?? 0) > 0) {
          const chip = makeElement("span", `status-chip status-${key}`);
          chip.append(
            makeElement("i"),
            document.createTextNode(`${t(`records.${key}`, key)} `),
            makeElement("b", "", String(persona[key])),
          );
          meta.append(chip);
        }
      }
      card.append(top, count, meta);
      container.append(card);
    }
  }

  function populatePersonaFilter() {
    const select = $("filter-persona");
    if (!select) {
      return;
    }
    const personas = state.overview?.personas || [];
    select.replaceChildren();
    select.add(new Option(t("recent.all_personas", "All AIs"), "__all__"));
    for (const persona of personas) {
      const name = persona.persona_name || persona.persona_id || t("personas.unknown", "Unidentified persona");
      const label = persona.persona_id && persona.persona_id !== name
        ? `${name} · ${persona.persona_id}`
        : name;
      select.add(new Option(label, persona.persona_id));
    }
    const current = state.persona === null ? "__all__" : state.persona;
    select.value = current;
    if (select.value !== current) {
      state.persona = null;
      select.value = "__all__";
    }
  }

  function populateStatusFilter() {
    const select = $("filter-status");
    select.replaceChildren();
    select.add(new Option(t("recent.all_status", "All statuses"), "__all__"));
    select.add(new Option(t("recent.status_pending", "Pending"), "0"));
    select.add(new Option(t("recent.status_enqueued", "Enqueued"), "1"));
    select.add(new Option(t("recent.status_done", "Confirmed"), "2"));
    select.value = state.status === null ? "__all__" : String(state.status);
  }

  function renderRecords() {
    const body = $("records-body");
    if (!body) {
      return;
    }
    body.replaceChildren();

    if (!state.records) {
      const row = makeElement("tr", "table-empty");
      const cell = makeElement("td", "", t("pagination.loading", "Loading…"));
      cell.colSpan = 6;
      row.append(cell);
      body.append(row);
      setText("pagination-summary", "—");
      $("prev-btn").disabled = true;
      $("next-btn").disabled = true;
      return;
    }

    const records = state.records;
    const items = records.items || [];
    if (!items.length) {
      const row = makeElement("tr", "table-empty");
      const cell = makeElement("td", "", t("pagination.empty", "No records match the current filters."));
      cell.colSpan = 6;
      row.append(cell);
      body.append(row);
    }

    for (const item of items) {
      const row = makeElement("tr");
      row.append(makeElement("td", "cell-time", formatTime(item.message_sent_time)));

      const aiCell = makeElement("td", "cell-ai");
      const aiName = item.persona_name || item.persona_id || t("personas.unknown", "Unidentified persona");
      aiCell.append(
        makeElement("strong", "", aiName),
        makeElement("span", "", item.persona_id || "—"),
      );
      row.append(aiCell);

      const roleCell = makeElement("td");
      const roleClass = item.role === "llm" ? "role-llm" : "role-user";
      const roleText = item.role === "llm"
        ? t("table.role_llm", "AI")
        : t("table.role_user", "User");
      roleCell.append(makeElement("span", `role-badge ${roleClass}`, roleText));
      row.append(roleCell);

      row.append(makeElement("td", "cell-speaker", item.speaker || "—"));
      row.append(makeElement("td", "cell-content", item.content || "—"));

      const statusCell = makeElement("td", "cell-status");
      const key = statusKey(item.status);
      const chip = makeElement("span", `status-chip ${key ? `status-${key}` : ""}`);
      chip.append(makeElement("i"), document.createTextNode(statusLabel(item.status)));
      statusCell.append(chip);
      row.append(statusCell);

      body.append(row);
    }

    setText(
      "pagination-summary",
      fmt("pagination.summary", {
        page: records.page,
        pages: records.pages,
        total: records.total,
      }),
    );
    $("prev-btn").disabled = state.loading || records.page <= 1;
    $("next-btn").disabled = state.loading || records.page >= records.pages;
    renderGenerated();
  }

  function renderGenerated() {
    const generated = state.overview?.generated_at || state.records?.generated_at;
    setText(
      "generated-at",
      generated ? fmt("generated", { time: formatTime(generated) }) : "",
    );
  }

  function updateButtons() {
    setText("refresh-label", state.loading ? t("refreshing", "Refreshing…") : t("refresh", "Refresh"));
    setText("sync-label", state.syncing ? t("syncing", "Syncing…") : t("sync", "Sync now"));
    setText(
      "health-label",
      state.healthLoading ? t("health.testing", "Testing…") : t("health.test", "Test connection"),
    );
    $("refresh-btn").disabled = state.loading;
    $("sync-btn").disabled = state.syncing;
    $("health-btn").disabled = state.healthLoading;
    if (state.records) {
      $("prev-btn").disabled = state.loading || state.records.page <= 1;
      $("next-btn").disabled = state.loading || state.records.page >= state.records.pages;
    }
  }

  function showNotice(message, isError = false) {
    $("notice-text").textContent = message;
    const notice = $("notice");
    notice.classList.toggle("is-error", Boolean(isError));
    notice.hidden = false;
    if (state.noticeTimer) {
      clearTimeout(state.noticeTimer);
    }
    state.noticeTimer = setTimeout(hideNotice, isError ? 15000 : 8000);
  }

  function hideNotice() {
    $("notice").hidden = true;
    if (state.noticeTimer) {
      clearTimeout(state.noticeTimer);
      state.noticeTimer = null;
    }
  }

  function recordsParams() {
    const params = { page: state.page, page_size: state.pageSize };
    if (state.persona !== null) {
      params.persona = state.persona;
    }
    if (state.status !== null) {
      params.status = state.status;
    }
    return params;
  }

  async function requestRecords() {
    const data = await bridge.apiGet("records", recordsParams());
    state.page = data.page || 1;
    return data;
  }

  async function loadRecords() {
    if (state.loading) {
      return;
    }
    state.loading = true;
    updateButtons();
    try {
      state.records = await requestRecords();
      renderRecords();
    } catch (error) {
      console.error(error);
      showNotice(t("notice.load_failed", "Failed to load console data."), true);
    } finally {
      state.loading = false;
      updateButtons();
    }
  }

  async function loadAll() {
    if (state.loading) {
      return;
    }
    state.loading = true;
    updateButtons();
    try {
      const [overview, records] = await Promise.all([
        bridge.apiGet("overview"),
        requestRecords(),
      ]);
      state.overview = overview;
      state.records = records;
      renderOverview();
      populatePersonaFilter();
      renderRecords();
    } catch (error) {
      console.error(error);
      showNotice(t("notice.load_failed", "Failed to load console data."), true);
    } finally {
      state.loading = false;
      updateButtons();
    }
  }

  async function checkHealth(showError = false) {
    if (state.healthLoading) {
      return;
    }
    state.healthLoading = true;
    updateButtons();
    renderHealth();
    try {
      state.health = await bridge.apiGet("health");
    } catch (error) {
      console.error(error);
      state.health = {
        ok: false,
        error: error?.message || t("health.summary_error", "Memory service is unreachable"),
        latency_ms: null,
      };
      if (showError) {
        showNotice(t("notice.health_failed", "Connection test failed."), true);
      }
    } finally {
      state.healthLoading = false;
      updateButtons();
      renderHealth();
    }
  }

  async function handleSync() {
    if (state.syncing) {
      return;
    }
    state.syncing = true;
    updateButtons();
    try {
      const result = await bridge.apiPost("sync", {});
      const outcome = result.outcome || {};
      if (result.ok) {
        const message = outcome.messages === 0
          ? t("notice.sync_no_pending", "Nothing pending.")
          : fmt("notice.sync_success", {
              flushed: outcome.flushed ?? 0,
              messages: outcome.messages ?? 0,
              batches: outcome.batches ?? 0,
              documents: outcome.documents ?? 0,
            });
        showNotice(message);
      } else {
        showNotice(
          fmt("notice.sync_failure", {
            error: outcome.error || result.message || "unknown",
          }),
          true,
        );
      }
      await Promise.all([loadAll(), checkHealth()]);
    } catch (error) {
      console.error(error);
      showNotice(
        fmt("notice.sync_failure", {
          error: error?.message || "unknown",
        }),
        true,
      );
    } finally {
      state.syncing = false;
      updateButtons();
    }
  }

  function bindEvents() {
    $("refresh-btn").addEventListener("click", async () => {
      await loadAll();
      await checkHealth();
    });
    $("sync-btn").addEventListener("click", handleSync);
    $("health-btn").addEventListener("click", () => checkHealth(true));
    $("notice-close").addEventListener("click", hideNotice);

    $("filter-persona").addEventListener("change", async (event) => {
      state.persona = event.target.value === "__all__" ? null : event.target.value;
      state.page = 1;
      await loadRecords();
    });
    $("filter-status").addEventListener("change", async (event) => {
      state.status = event.target.value === "__all__" ? null : Number(event.target.value);
      state.page = 1;
      await loadRecords();
    });
    $("prev-btn").addEventListener("click", async () => {
      if (state.page <= 1) {
        return;
      }
      state.page -= 1;
      await loadRecords();
    });
    $("next-btn").addEventListener("click", async () => {
      if (!state.records || state.page >= state.records.pages) {
        return;
      }
      state.page += 1;
      await loadRecords();
    });

    bridge.onContext(() => {
      applyTranslations();
      populateStatusFilter();
      renderHealth();
      if (state.overview) {
        renderOverview();
        populatePersonaFilter();
      }
      renderRecords();
      updateButtons();
    });
  }

  async function init() {
    await bridge.ready();
    applyTranslations();
    populateStatusFilter();
    bindEvents();
    updateButtons();
    await Promise.all([loadAll(), checkHealth()]);
  }

  init().catch((error) => {
    console.error(error);
    showNotice(t("notice.load_failed", "Failed to load console data."), true);
  });
}
