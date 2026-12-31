import {
  $,
  bridge,
  catalogItem,
  contextOptionLabel,
  fmt,
  formatTime,
  legacyAssigned,
  makeElement,
  platformShort,
  populateAiContextSelect,
  profileAsCatalogItem,
  robotName,
  selectedCatalogItem,
  setText,
  state,
  statusKey,
  statusLabel,
  t,
  updateButtons,
} from "./core.js";
import {
  applySettingsTranslations,
  renderAiSettings,
} from "./settings.js";

// Console page rendering and filter option population.

function applyTranslations() {
  document.documentElement.lang = bridge.getLocale() || "zh-CN";
  document.title = t("title", "Memory Console");
  setText("hero-title", t("heading", "Memory Console"));
  setText("hero-subtitle", t("subtitle", ""));
  $("ai-context").setAttribute("aria-label", t("context.label", "Settings target"));

  setText("health-title", t("health.title", "Hindsight connection"));
  setText("health-label", t("health.test", "Test connection"));
  setText("current-robot-title", t("current_robot.title", "Current robot memory bank"));
  setText("current-robot-settings-label", t("ai_banks.settings_button", "Settings"));
  setText("records-title", t("records.title", "Local records"));
  setText("records-pending-label", t("records.pending", "Pending"));
  setText("records-enqueued-label", t("records.enqueued", "Enqueued"));
  setText("records-done-label", t("records.done", "Confirmed"));
  setText("operations-title", t("operations.title", "In-flight sync batches"));
  setText("operations-hint", t("operations.hint", ""));
  setText("recent-title", t("recent.title", "Recent records"));
  setText("recent-subtitle", t("recent.subtitle", ""));
  setText("filter-ai-label", t("recent.filter_ai", "AI"));
  setText("filter-status-label", t("recent.filter_status", "Delivery status"));
  setText("records-refresh-label", t("refresh", "Refresh"));
  const recordsRefresh = $("records-refresh-btn");
  recordsRefresh.setAttribute(
    "aria-label",
    t("records.refresh", "Refresh recent records"),
  );
  recordsRefresh.title = t("records.refresh", "Refresh recent records");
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
  setText("settings-btn-label", t("settings.button", "Settings"));
  applySettingsTranslations();

  populateStatusFilter();
  populateAiContextSelect();
  renderHealth();
  if (state.overview) {
    renderOverview();
    populateAiFilter();
  }
  if (state.settingsOpen) {
    renderAiSettings({ preserveBank: true });
  }
  renderRecords();
  updateButtons();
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
  const totals = data.totals || {};
  const operations = data.operations || {};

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

  renderCurrentRobotCard();
  renderLegacyBanner();
  renderGenerated();
}

function appendStatusChips(container, counts) {
  for (const key of ["pending", "enqueued", "done"]) {
    if ((counts[key] ?? 0) > 0) {
      const chip = makeElement("span", `status-chip status-${key}`);
      chip.append(
        makeElement("i"),
        document.createTextNode(`${t(`records.${key}`, key)} `),
        makeElement("b", "", String(counts[key])),
      );
      container.append(chip);
    }
  }
}

function renderCurrentRobotCard() {
  const card = $("current-robot-card");
  if (!card) {
    return;
  }
  const item = selectedCatalogItem();
  const status = $("current-robot-status");
  const empty = $("current-robot-empty");
  const body = $("current-robot-body");
  const settings = $("current-robot-settings");
  const hint = $("current-robot-hint");
  const chips = $("current-robot-chips");

  if (!item) {
    status.hidden = true;
    settings.hidden = true;
    body.hidden = true;
    empty.hidden = false;
    empty.textContent = t(
      "ai_settings.empty",
      "No robots are available. Configure a platform in AstrBot first.",
    );
    chips.replaceChildren();
    return;
  }

  const profile = (state.overview?.ai_profiles || []).find(
    (entry) => entry.ai_id === item.ai_id,
  );
  const platform = platformShort(item);
  const configured = Boolean(item.has_profile && item.bank_confirmed);
  empty.hidden = true;
  body.hidden = false;
  settings.hidden = false;
  status.hidden = false;
  status.className = configured ? "pill is-ok" : "pill";
  status.textContent = !item.has_profile
    ? t("ai_banks.not_configured", "Not enabled")
    : configured
      ? t("ai_banks.configured", "Configured")
      : t("ai_banks.unconfigured", "Needs configuration");
  setText("current-robot-avatar", Array.from(platform)[0] || "?");
  setText("current-robot-name", robotName(item));
  setText("current-robot-platform", platform);

  const bankId = item.bank_id || profile?.bank_id || "";
  setText("current-robot-bank-id", bankId || "—");
  $("current-robot-bank-id").title = bankId;
  setText("current-robot-records", String(profile?.total ?? 0));
  setText("current-robot-records-unit", t("ai_banks.records_unit", "records"));
  chips.replaceChildren();
  if (profile) {
    appendStatusChips(chips, profile);
  }
  chips.hidden = chips.childElementCount === 0;
  hint.hidden = Boolean(item.has_profile);
  hint.textContent = item.has_profile
    ? ""
    : t(
        "current_robot.not_created",
        "No memory bank yet. Open settings to create one.",
      );
}

function renderLegacyBanner() {
  const banner = $("legacy-banner");
  const data = state.overview;
  if (!banner || !data) {
    return;
  }
  const legacy = data.legacy || {};
  const bankId = legacy.bank_id || data.server?.legacy_bank_id || "";
  const show =
    (legacy.total ?? 0) > 0 &&
    !legacyAssigned() &&
    bankId &&
    bankId !== state.dismissedLegacyBankId;
  banner.hidden = !show;
  if (!show) {
    return;
  }
  setText("legacy-banner-title", t("legacy.title", "Legacy shared bank detected"));
  setText(
    "legacy-banner-text",
    fmt(
      "legacy.body",
      { count: legacy.total ?? 0 },
      "The legacy shared bank still holds {count} records. Choose it for the matching robot in settings, or select a new bank. The legacy bank will be kept.",
    ),
  );
  setText("legacy-banner-settings-label", t("legacy.action", "Open settings"));
  setText("legacy-banner-dismiss-label", t("legacy.dismiss", "Dismiss"));
}

function populateAiFilter() {
  const select = $("filter-ai");
  if (!select) {
    return;
  }
  const profiles = state.overview?.ai_profiles || [];
  const legacy = state.overview?.legacy || {};
  select.replaceChildren();
  select.add(new Option(t("recent.all_ais", "All AIs"), "__all__"));
  for (const profile of profiles) {
    const item = catalogItem(profile.ai_id) || profileAsCatalogItem(profile);
    select.add(new Option(contextOptionLabel(item), profile.ai_id));
  }
  if ((legacy.total ?? 0) > 0 && !legacyAssigned()) {
    select.add(new Option(t("recent.legacy_records", "Legacy shared records"), "__legacy__"));
  }
  let current = "__all__";
  if (state.aiFilter === "") {
    current = "__legacy__";
  } else if (state.aiFilter) {
    current = state.aiFilter;
  }
  select.value = current;
  if (select.value !== current) {
    state.aiFilter = null;
    select.value = "__all__";
  }
}

function populateStatusFilter() {
  const select = $("filter-status");
  if (!select) {
    return;
  }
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
    const cell = makeElement(
      "td",
      "",
      t("pagination.empty", "No records match the current filters."),
    );
    cell.colSpan = 6;
    row.append(cell);
    body.append(row);
  }

  for (const record of items) {
    const row = makeElement("tr");
    row.append(makeElement("td", "cell-time", formatTime(record.message_sent_time)));

    const aiCell = makeElement("td", "cell-ai");
    let item = record.ai_id
      ? catalogItem(record.ai_id) || profileAsCatalogItem(record)
      : null;
    if (!item) {
      const owner = (state.overview?.ai_profiles || []).find(
        (profile) => profile.bank_id === record.bank_id,
      );
      if (owner) {
        item = catalogItem(owner.ai_id) || profileAsCatalogItem(owner);
      }
    }
    const aiName = item
      ? robotName(item)
      : t("recent.legacy_records", "Legacy shared records");
    const aiSub = item
      ? platformShort(item)
      : "";
    aiCell.append(
      makeElement("strong", "", aiName),
      makeElement("span", "", aiSub),
    );
    row.append(aiCell);

    const roleCell = makeElement("td");
    const roleClass = record.role === "llm" ? "role-llm" : "role-user";
    const roleText = record.role === "llm"
      ? t("table.role_llm", "AI")
      : t("table.role_user", "User");
    roleCell.append(makeElement("span", `role-badge ${roleClass}`, roleText));
    row.append(roleCell);

    row.append(makeElement("td", "cell-speaker", record.speaker || "—"));
    row.append(makeElement("td", "cell-content", record.content || "—"));

    const statusCell = makeElement("td", "cell-status");
    const key = statusKey(record.status);
    const chip = makeElement("span", `status-chip ${key ? `status-${key}` : ""}`);
    chip.append(makeElement("i"), document.createTextNode(statusLabel(record.status)));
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

export {
  applyTranslations,
  populateAiFilter,
  renderCurrentRobotCard,
  renderHealth,
  renderLegacyBanner,
  renderOverview,
  renderRecords,
};
