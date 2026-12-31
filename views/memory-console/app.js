const bridge = window.AstrBotPluginView;

if (!bridge) {
  document.body.textContent = "AstrBot plugin bridge is unavailable.";
} else {
  const $ = (id) => document.getElementById(id);

  const state = {
    page: 1,
    pageSize: 20,
    aiFilter: null,
    status: null,
    overview: null,
    records: null,
    catalog: [],
    selectedAiId: null,
    dismissedLegacyBankId: null,
    health: null,
    loading: false,
    syncing: false,
    healthLoading: false,
    settingsOpen: false,
    settingsTab: "ai",
    settingsLoading: false,
    settingsSaving: false,
    aiSettingsSaving: false,
    settingsData: null,
    settingsPreviousFocus: null,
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

  function platformTypeLabel(platform) {
    const keys = {
      qq_official: "platform.qq_official",
      qq_official_webhook: "platform.qq_official_webhook",
      aiocqhttp: "platform.aiocqhttp",
    };
    const key = keys[platform];
    return key ? t(key, platform || "—") : platform || "—";
  }

  function platformShort(item) {
    return platformTypeLabel(item?.platform_name || item?.platform_id || "");
  }

  function platformFull(item) {
    const short = platformShort(item);
    if (item?.platform_id && item.platform_id !== short) {
      return `${short} · ${item.platform_id}`;
    }
    return short;
  }

  function botDisplay(item) {
    if (item?.account_hint) {
      return `${t("identity.account", "Account")} ${item.account_hint}`;
    }
    return item?.bot_id || "—";
  }

  function personaDisplay(item) {
    const personaId = item?.persona_id || "";
    if (!personaId) {
      return t("ai_banks.unknown", "Unidentified persona");
    }
    if (personaId === "default") {
      return `${t("identity.default_persona", "Default persona")} (default)`;
    }
    const name = item?.persona_name || personaId;
    return name === personaId ? personaId : `${name} (${personaId})`;
  }

  function profileAsCatalogItem(profile) {
    return {
      ai_id: profile.ai_id,
      platform_id: profile.platform_id || "",
      platform_name: profile.platform_name || profile.platform_id || "",
      bot_id: profile.bot_id || "",
      account_hint: "",
      persona_id: profile.persona_id || "",
      persona_name: profile.persona_name || profile.persona_id || "",
      has_profile: true,
      bank_id: profile.bank_id || "",
      bank_confirmed: Boolean(profile.bank_confirmed),
    };
  }

  function catalogItem(aiId) {
    return state.catalog.find((item) => item.ai_id === aiId) || null;
  }

  function ensureCatalogItem(profile) {
    let item = catalogItem(profile.ai_id);
    if (item) {
      item.has_profile = true;
      item.bank_id = profile.bank_id || item.bank_id || "";
      item.bank_confirmed = Boolean(profile.bank_confirmed);
      return item;
    }
    item = profileAsCatalogItem(profile);
    state.catalog.push(item);
    return item;
  }

  function mergeCatalogWithProfiles(profiles) {
    for (const profile of profiles || []) {
      ensureCatalogItem(profile);
    }
  }

  function selectedCatalogItem() {
    return catalogItem(state.selectedAiId);
  }

  function legacyBankId() {
    return state.overview?.legacy?.bank_id || state.overview?.server?.legacy_bank_id || "";
  }

  function contextOptionLabel(item) {
    const parts = [personaDisplay(item), platformShort(item), botDisplay(item)];
    if (!item.has_profile) {
      parts.push(t("ai_banks.not_configured", "Not enabled"));
    } else if (!item.bank_confirmed) {
      parts.push(t("ai_banks.unconfigured", "Needs configuration"));
    }
    return parts.join(" · ");
  }

  function contextAiId() {
    const stored = state.selectedAiId;
    if (stored && catalogItem(stored)) {
      return stored;
    }
    const withProfile = state.catalog.filter((item) => item.has_profile);
    const pending = withProfile.find((item) => !item.bank_confirmed);
    if (pending) {
      return pending.ai_id;
    }
    if (withProfile.length) {
      return withProfile[0].ai_id;
    }
    return state.catalog[0]?.ai_id || null;
  }

  function populateAiContextSelect() {
    const select = $("ai-context");
    if (!select) {
      return;
    }
    select.replaceChildren();
    if (!state.catalog.length) {
      select.add(new Option(t("context.placeholder", "No robots or personas found"), ""));
      select.disabled = true;
      state.selectedAiId = null;
      return;
    }
    select.disabled = false;
    for (const item of state.catalog) {
      select.add(new Option(contextOptionLabel(item), item.ai_id));
    }
    state.selectedAiId = contextAiId();
    if (state.selectedAiId) {
      select.value = state.selectedAiId;
    }
  }

  function selectAiContext(aiId) {
    if (!catalogItem(aiId)) {
      return;
    }
    state.selectedAiId = aiId;
    const select = $("ai-context");
    if (select) {
      select.value = aiId;
    }
    if (state.settingsOpen) {
      renderAiSettings();
    }
  }

  function selectProfileContext(profile) {
    ensureCatalogItem(profile);
    populateAiContextSelect();
    selectAiContext(profile.ai_id);
  }

  function applyTranslations() {
    document.documentElement.lang = bridge.getLocale() || "zh-CN";
    document.title = t("title", "Memory Console");
    setText("hero-eyebrow", t("eyebrow", "Hindsight Memory"));
    setText("hero-title", t("heading", "Memory Console"));
    setText("hero-subtitle", t("subtitle", ""));
    setText("context-label", t("context.label", "Settings target"));
    $("ai-context").setAttribute("aria-label", t("context.label", "Settings target"));

    setText("health-title", t("health.title", "Hindsight connection"));
    setText("health-label", t("health.test", "Test connection"));
    setText("bank-title", t("bank.title", "Legacy shared bank"));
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
    setText("ai-banks-title", t("ai_banks.title", "AI memory banks"));
    setText("ai-banks-subtitle", t("ai_banks.subtitle", ""));
    setText("recent-title", t("recent.title", "Recent records"));
    setText("recent-subtitle", t("recent.subtitle", ""));
    setText("filter-ai-label", t("recent.filter_ai", "AI"));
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

  function applyAiSettingsTranslations() {
    setText("ai-settings-section-title", t("ai_settings.identity_title", "Selected AI"));
    setText("ai-settings-bank-label", t("ai_settings.bank_label", "Memory bank ID"));
    setText("ai-use-legacy-label", t("ai_settings.use_legacy", "Use legacy shared bank"));
    setText("ai-settings-note", t("ai_settings.note", ""));
    setText("ai-settings-cancel-label", t("ai_settings.cancel", "Close"));
    updateAiSettingsLabels();
  }

  function applySettingsTranslations() {
    setText("settings-eyebrow", t("eyebrow", "Hindsight Memory"));
    setText("settings-tab-ai-label", t("ai_settings.tab", "AI memory bank"));
    setText("settings-tab-global-label", t("ai_settings.global_tab", "Global settings"));
    setText("settings-connection-title", t("settings.sections.connection", "Hindsight connection"));
    setText("settings-sync-title", t("settings.sections.sync", "Sync settings"));
    setText("settings-recall-title", t("settings.sections.recall", "Recall settings"));
    setText("settings-identity-title", t("settings.sections.identity", "Memory display names"));
    setText("settings-host-label", t("settings.fields.host", "Service address"));
    setText("settings-port-label", t("settings.fields.port", "Port"));
    setText("settings-bank-label", t("settings.fields.bank", "Legacy shared bank ID"));
    setText("settings-bank-note", t("settings.fields.bank_note", "Only used by legacy shared records"));
    setText("settings-token-label", t("settings.fields.token", "Auth token (optional)"));
    setText("settings-clear-token-label", t("settings.fields.clear_token", "Clear token"));
    setText("settings-batch-label", t("settings.fields.batch", "Batch character limit"));
    setText("settings-daily-label", t("settings.fields.daily", "Daily catch-up time"));
    setText("settings-recall-quantity-label", t("settings.fields.recall_quantity", "Recall item cap"));
    setText("settings-recall-tokens-label", t("settings.fields.recall_tokens", "Recall token budget"));
    setText("settings-user-label", t("settings.fields.user", "User display name"));
    setText("settings-ai-label", t("settings.fields.ai", "AI display name"));
    setText("settings-note", t("settings.note", ""));
    setText("settings-cancel-label", t("settings.cancel", "Cancel"));
    setText(
      "settings-save-label",
      state.settingsSaving
        ? t("settings.saving", "Saving…")
        : t("settings.save", "Save settings"),
    );
    setText("settings-close", "×");
    $("settings-close").setAttribute("aria-label", t("settings.close", "Close settings"));
    applyAiSettingsTranslations();
    updateSettingsTokenState();
  }

  function updateSettingsHeader() {
    if (state.settingsTab === "ai") {
      setText("settings-title", t("ai_settings.title", "AI memory settings"));
      setText("settings-subtitle", t("ai_settings.subtitle", ""));
    } else {
      setText("settings-title", t("settings.title", "Plugin settings"));
      setText("settings-subtitle", t("settings.subtitle", ""));
    }
  }

  function updateAiSettingsLabels() {
    const item = selectedCatalogItem();
    let key = "ai_settings.save_update";
    let fallback = "Save changes";
    if (!item) {
      key = "ai_settings.save_update";
    } else if (!item.has_profile) {
      key = "ai_settings.save_create";
      fallback = "Create and enable";
    } else if (!item.bank_confirmed) {
      key = "ai_settings.save_confirm";
      fallback = "Confirm and enable";
    }
    setText(
      "ai-settings-save-label",
      state.aiSettingsSaving
        ? t("ai_settings.saving", "Saving…")
        : t(key, fallback),
    );
  }

  function updateSettingsTokenState() {
    const configured = Boolean(state.settingsData?.token_configured);
    setText(
      "settings-token-state",
      configured
        ? t("settings.fields.token_configured", "Configured")
        : t("settings.fields.token_missing", "Not configured"),
    );
    const tokenInput = $("settings-token");
    const clearCheckbox = $("settings-clear-token");
    tokenInput.placeholder = configured
      ? t("settings.fields.token_placeholder_keep", "Leave blank to keep the current token")
      : t("settings.fields.token_placeholder_set", "Entering a value replaces the current token");
    clearCheckbox.disabled = !configured || state.settingsSaving;
    tokenInput.disabled = clearCheckbox.checked || state.settingsSaving;
  }

  function showSettingsError(message) {
    const element = $("settings-error");
    element.textContent = message || "";
    element.hidden = !message;
  }

  function showAiSettingsError(message) {
    const element = $("ai-settings-error");
    element.textContent = message || "";
    element.hidden = !message;
  }

  function populateSettings(data) {
    state.settingsData = data;
    const values = data.values || {};
    $("settings-host").value = values.hindsight_host ?? "";
    $("settings-port").value = values.hindsight_port ?? "";
    $("settings-bank").value = values.hindsight_bank_id ?? data.legacy_bank_id ?? "";
    $("settings-batch").value = values.sync_batch_chars ?? "";
    $("settings-daily").value = values.sync_daily_time ?? "";
    $("settings-recall-quantity").value = values.recall_memory_quantity ?? "";
    $("settings-recall-tokens").value = values.recall_max_tokens ?? "";
    $("settings-user").value = values.user_nickname ?? "";
    $("settings-ai").value = values.llm_nickname ?? "";
    $("settings-token").value = "";
    $("settings-clear-token").checked = false;
    showSettingsError("");
    updateSettingsTokenState();
  }

  async function loadSettings() {
    state.settingsLoading = true;
    updateButtons();
    try {
      const data = await bridge.apiGet("settings");
      if (!data?.available) {
        throw new Error(t("settings.load_failed", "Failed to load settings."));
      }
      populateSettings(data);
      if (state.settingsOpen) {
        if (state.settingsTab === "ai") {
          const input = $("ai-settings-bank");
          if (input && !input.disabled) {
            input.focus();
          }
        } else {
          $("settings-host").focus();
        }
      }
    } catch (error) {
      console.error(error);
      showSettingsError(t("settings.load_failed", "Failed to load settings."));
      if (state.settingsTab === "ai") {
        showNotice(t("settings.load_failed", "Failed to load settings."), true);
      }
    } finally {
      state.settingsLoading = false;
      updateButtons();
    }
  }

  function appendSummaryRow(container, labelKey, fallback, value) {
    const row = makeElement("div");
    row.append(
      makeElement("dt", "", t(labelKey, fallback)),
      makeElement("dd", "", value || "—"),
    );
    container.append(row);
  }

  function renderAiSettings({ preserveBank = false } = {}) {
    const container = $("ai-settings-summary");
    const input = $("ai-settings-bank");
    if (!container || !input) {
      return;
    }
    const previous = input.value;
    const item = selectedCatalogItem();
    container.replaceChildren();
    if (!item) {
      container.append(
        makeElement(
          "div",
          "empty-state",
          t(
            "ai_settings.empty",
            "No robots or personas are available. Configure a platform and persona in AstrBot first.",
          ),
        ),
      );
      input.value = "";
      input.placeholder = t("ai_settings.bank_placeholder_new", "Leave blank to generate a UUIDv7");
      setText("ai-settings-status", "");
      setText("ai-settings-pending", "");
      updateAiSettingsLabels();
      updateButtons();
      return;
    }

    const statusKey = !item.has_profile
      ? "ai_settings.status_missing"
      : item.bank_confirmed
        ? "ai_settings.status_configured"
        : "ai_settings.status_unconfigured";
    const statusFallback = !item.has_profile
      ? "Not enabled"
      : item.bank_confirmed
        ? "Configured"
        : "Needs configuration";
    const statusText = t(statusKey, statusFallback);

    input.value = preserveBank ? previous : item.bank_id || "";
    input.placeholder = item.has_profile
      ? t("ai_settings.bank_placeholder_keep", "Current memory bank ID")
      : t("ai_settings.bank_placeholder_new", "Leave blank to generate a UUIDv7");
    appendSummaryRow(container, "ai_settings.platform", "Platform instance", platformFull(item));
    appendSummaryRow(container, "ai_settings.bot", "Robot account", botDisplay(item));
    appendSummaryRow(container, "ai_settings.persona", "Persona", personaDisplay(item));
    appendSummaryRow(container, "ai_settings.status", "Status", statusText);
    setText("ai-settings-status", statusText);

    const profile = (state.overview?.ai_profiles || []).find(
      (entry) => entry.ai_id === item.ai_id,
    );
    const pending = profile?.pending ?? 0;
    if (!item.has_profile) {
      setText(
        "ai-settings-pending",
        t(
          "ai_settings.pending_create",
          "Saving creates this AI's profile. Its bank will be ready before the first message.",
        ),
      );
    } else if (!item.bank_confirmed) {
      setText(
        "ai-settings-pending",
        pending > 0
          ? fmt(
              "ai_settings.pending_unconfigured",
              { pending },
              "Local pending records: {pending}. They will be submitted after saving.",
            )
          : t(
              "ai_settings.pending_unconfigured_none",
              "This AI is recording locally and is not submitting to Hindsight yet.",
            ),
      );
    } else {
      setText(
        "ai-settings-pending",
        pending > 0
          ? fmt(
              "ai_settings.pending_configured",
              { pending },
              "Local pending records: {pending}. Saving will trigger a sync.",
            )
          : t(
              "ai_settings.pending_configured_none",
              "This AI is configured. Saving will trigger a sync.",
            ),
      );
    }
    updateAiSettingsLabels();
    updateButtons();
  }

  function setSettingsTab(tab) {
    state.settingsTab = tab === "global" ? "global" : "ai";
    const showAi = state.settingsTab === "ai";
    $("ai-settings-form").hidden = !showAi;
    $("settings-form").hidden = showAi;
    $("settings-tab-ai").classList.toggle("is-active", showAi);
    $("settings-tab-global").classList.toggle("is-active", !showAi);
    $("settings-tab-ai").setAttribute("aria-selected", String(showAi));
    $("settings-tab-global").setAttribute("aria-selected", String(!showAi));
    if (showAi) {
      renderAiSettings();
    }
    updateSettingsHeader();
    updateButtons();
  }

  function openSettings(tab = null) {
    if (state.settingsOpen) {
      if (tab) {
        setSettingsTab(tab);
      }
      return;
    }
    state.settingsPreviousFocus = document.activeElement;
    state.settingsOpen = true;
    showSettingsError("");
    showAiSettingsError("");
    $("settings-modal").hidden = false;
    document.body.classList.add("modal-open");
    const target = tab || (selectedCatalogItem() ? "ai" : "global");
    setSettingsTab(target);
    loadSettings();
  }

  function closeSettings(force = false) {
    if ((state.settingsSaving || state.aiSettingsSaving) && !force) {
      return;
    }
    state.settingsOpen = false;
    $("settings-modal").hidden = true;
    document.body.classList.remove("modal-open");
    showSettingsError("");
    showAiSettingsError("");
    if (state.settingsPreviousFocus && typeof state.settingsPreviousFocus.focus === "function") {
      state.settingsPreviousFocus.focus();
    }
    state.settingsPreviousFocus = null;
  }

  async function handleSettingsSave(event) {
    event.preventDefault();
    if (state.settingsSaving) {
      return;
    }
    showSettingsError("");
    showAiSettingsError("");
    const payload = {
      hindsight_host: $("settings-host").value.trim(),
      hindsight_port: Number($("settings-port").value),
      hindsight_token: $("settings-token").value,
      clear_token: $("settings-clear-token").checked,
      hindsight_bank_id: $("settings-bank").value.trim(),
      sync_batch_chars: Number($("settings-batch").value),
      sync_daily_time: $("settings-daily").value,
      recall_memory_quantity: Number($("settings-recall-quantity").value),
      recall_max_tokens: Number($("settings-recall-tokens").value),
      user_nickname: $("settings-user").value,
      llm_nickname: $("settings-ai").value,
    };

    state.settingsSaving = true;
    updateButtons();
    applySettingsTranslations();
    try {
      const result = await bridge.apiPost("settings", payload);
      state.settingsSaving = false;
      closeSettings(true);
      if (result.reloaded) {
        showNotice(t("settings.saved_reloaded", "Settings saved and plugin reloaded."));
      } else if (result.reload_error) {
        showNotice(
          fmt("settings.saved_reload_failed", { error: result.reload_error }),
          true,
        );
      } else {
        showNotice(
          t("settings.saved_reload_required", "Settings saved. Reload the plugin to apply."),
        );
      }
      await Promise.all([loadAll(), checkHealth()]);
    } catch (error) {
      console.error(error);
      showSettingsError(
        fmt("settings.save_failed", {
          error: error?.message || "unknown",
        }),
      );
    } finally {
      state.settingsSaving = false;
      updateButtons();
      applySettingsTranslations();
    }
  }

  async function handleAiSettingsSave(event) {
    event.preventDefault();
    if (state.aiSettingsSaving) {
      return;
    }
    showAiSettingsError("");
    const item = selectedCatalogItem();
    if (!item) {
      showAiSettingsError(
        t("ai_settings.no_selection", "Select a robot and persona first."),
      );
      return;
    }
    const bank = $("ai-settings-bank").value.trim();
    if (item.has_profile && !bank) {
      showAiSettingsError(t("ai_settings.bank_required", "Memory bank ID is required."));
      $("ai-settings-bank").focus();
      return;
    }

    state.aiSettingsSaving = true;
    updateButtons();
    let savedBank = bank;
    try {
      let result;
      if (item.has_profile) {
        result = await bridge.apiPost("ai-profiles/update", {
          ai_id: item.ai_id,
          bank_id: bank,
        });
      } else {
        result = await bridge.apiPost("ai-profiles", {
          platform_id: item.platform_id,
          platform_name: item.platform_name,
          bot_id: item.bot_id,
          persona_id: item.persona_id,
          bank_id: bank,
        });
      }
      savedBank = result?.profile?.bank_id || bank;
    } catch (error) {
      console.error(error);
      showAiSettingsError(
        fmt("ai_settings.save_failed", {
          error: error?.message || "unknown",
        }),
      );
      return;
    } finally {
      state.aiSettingsSaving = false;
      updateButtons();
    }

    closeSettings(true);
    showNotice(
      fmt(
        item.has_profile ? "ai_settings.updated" : "ai_settings.created",
        { bank: savedBank || "—" },
      ),
    );
    await Promise.all([loadAll(), checkHealth()]);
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

    setText("bank-id", server.legacy_bank_id || "—");
    $("bank-id").title = server.legacy_bank_id || "";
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

    renderAiBanks();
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

  function renderAiBankCard(profile) {
    const item = catalogItem(profile.ai_id) || profileAsCatalogItem(profile);
    const configured = Boolean(profile.bank_confirmed);
    const card = makeElement(
      "article",
      `persona-card${configured ? "" : " is-unconfigured"}`,
    );
    const top = makeElement("div", "persona-top");
    const displayName = personaDisplay(item);
    const avatar = makeElement(
      "span",
      "persona-avatar",
      Array.from(displayName)[0] || "?",
    );
    const titleWrap = makeElement("div", "persona-title");
    titleWrap.append(
      makeElement("p", "persona-name", displayName),
      makeElement(
        "p",
        "persona-id",
        `${platformShort(item)} · ${botDisplay(item)}`,
      ),
    );
    const status = makeElement(
      "span",
      `pill persona-status${configured ? " is-ok" : " is-warn"}`,
      configured
        ? t("ai_banks.configured", "Configured")
        : t("ai_banks.unconfigured", "Needs configuration"),
    );
    top.append(avatar, titleWrap, status);

    const bankId = makeElement("code", "bank-id", profile.bank_id || "—");
    bankId.title = profile.bank_id || "";
    const count = makeElement("div", "persona-count");
    count.append(
      makeElement("strong", "", String(profile.total ?? 0)),
      makeElement("span", "", t("ai_banks.records_unit", "records")),
    );
    const meta = makeElement("div", "persona-meta");
    appendStatusChips(meta, profile);
    const actions = makeElement("div", "card-actions");
    const button = makeElement(
      "button",
      "btn btn-small",
      t("ai_banks.settings_button", "Settings"),
    );
    button.type = "button";
    button.addEventListener("click", () => {
      selectProfileContext(profile);
      openSettings("ai");
    });
    actions.append(button);
    card.append(top, bankId, count, meta, actions);
    return card;
  }

  function renderLegacyCard(legacy, server, profiles) {
    const bankId = legacy.bank_id || server.legacy_bank_id || "";
    const assigned = profiles.find((profile) => profile.bank_id === bankId);
    const assignedItem = assigned
      ? catalogItem(assigned.ai_id) || profileAsCatalogItem(assigned)
      : null;
    const card = makeElement("article", "persona-card legacy-card");
    const top = makeElement("div", "persona-top");
    const avatar = makeElement("span", "persona-avatar", "旧");
    const titleWrap = makeElement("div", "persona-title");
    titleWrap.append(
      makeElement("p", "persona-name", t("ai_banks.legacy_title", "Legacy shared bank")),
      makeElement(
        "p",
        "persona-id",
        assignedItem
          ? fmt(
              "ai_banks.legacy_assigned",
              { name: `${personaDisplay(assignedItem)} · ${platformShort(assignedItem)}` },
              "Used by {name}",
            )
          : t("ai_banks.legacy_unassigned", "Not assigned to any AI"),
      ),
    );
    const status = makeElement(
      "span",
      "pill persona-status",
      t("ai_banks.legacy_badge", "Legacy"),
    );
    top.append(avatar, titleWrap, status);
    const bank = makeElement("code", "bank-id", bankId || "—");
    bank.title = bankId || "";
    const count = makeElement("div", "persona-count");
    count.append(
      makeElement("strong", "", String(legacy.total ?? 0)),
      makeElement("span", "", t("ai_banks.records_unit", "records")),
    );
    const meta = makeElement("div", "persona-meta");
    appendStatusChips(meta, legacy);
    const actions = makeElement("div", "card-actions");
    const button = makeElement(
      "button",
      "btn btn-small",
      assignedItem
        ? t("ai_banks.settings_button", "Settings")
        : t("ai_banks.legacy_configure", "Configure"),
    );
    button.type = "button";
    button.addEventListener("click", () => {
      if (assigned) {
        selectProfileContext(assigned);
      }
      openSettings("ai");
    });
    actions.append(button);
    card.append(top, bank, count, meta, actions);
    return card;
  }

  function renderAiBanks() {
    const data = state.overview;
    const container = $("ai-banks-list");
    if (!data || !container) {
      return;
    }
    const profiles = data.ai_profiles || [];
    const legacy = data.legacy || {};
    const server = data.server || {};
    container.replaceChildren();
    setText("ai-banks-count", fmt("ai_banks.count", { count: profiles.length }));
    let count = 0;
    if ((legacy.total ?? 0) > 0) {
      container.append(renderLegacyCard(legacy, server, profiles));
      count += 1;
    }
    for (const profile of profiles) {
      container.append(renderAiBankCard(profile));
      count += 1;
    }
    if (!count) {
      container.append(
        makeElement(
          "div",
          "empty-state",
          t(
            "ai_banks.empty",
            "No AI memory banks yet. A profile appears after an AI talks, or you can preconfigure one from the selector above.",
          ),
        ),
      );
    }
  }

  function renderLegacyBanner() {
    const banner = $("legacy-banner");
    const data = state.overview;
    if (!banner || !data) {
      return;
    }
    const legacy = data.legacy || {};
    const profiles = data.ai_profiles || [];
    const bankId = legacy.bank_id || data.server?.legacy_bank_id || "";
    const assigned = profiles.some((profile) => profile.bank_id === bankId);
    const show =
      (legacy.total ?? 0) > 0 &&
      !assigned &&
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
        "The legacy shared bank still holds {count} records. Choose it for the matching robot and persona in settings, or select a new bank. The legacy bank will be kept.",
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
    if ((legacy.total ?? 0) > 0) {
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
      const item = record.ai_id
        ? catalogItem(record.ai_id) || profileAsCatalogItem(record)
        : null;
      const aiName = item
        ? personaDisplay(item)
        : record.persona_name || record.persona_id || t("ai_banks.unknown", "Unidentified persona");
      const aiSub = item
        ? `${platformShort(item)} · ${botDisplay(item)}`
        : t("recent.legacy_records", "Legacy shared records");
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

  function updateButtons() {
    const item = selectedCatalogItem();
    setText("refresh-label", state.loading ? t("refreshing", "Refreshing…") : t("refresh", "Refresh"));
    setText("sync-label", state.syncing ? t("syncing", "Syncing…") : t("sync", "Sync now"));
    setText(
      "settings-save-label",
      state.settingsSaving ? t("settings.saving", "Saving…") : t("settings.save", "Save settings"),
    );
    setText(
      "health-label",
      state.healthLoading ? t("health.testing", "Testing…") : t("health.test", "Test connection"),
    );
    $("refresh-btn").disabled = state.loading;
    $("sync-btn").disabled = state.syncing;
    $("settings-btn").disabled = state.settingsLoading || state.settingsSaving || state.aiSettingsSaving;
    $("settings-save").disabled =
      state.settingsSaving || state.settingsLoading || !state.settingsData;
    $("settings-cancel").disabled = state.settingsSaving;
    $("settings-tab-ai").disabled = state.settingsSaving || state.aiSettingsSaving;
    $("settings-tab-global").disabled = state.settingsSaving || state.aiSettingsSaving;
    $("ai-settings-bank").disabled = !item || state.aiSettingsSaving;
    $("ai-settings-save").disabled = !item || state.aiSettingsSaving;
    $("ai-settings-cancel").disabled = state.aiSettingsSaving;
    $("ai-use-legacy").disabled = !item || state.aiSettingsSaving || !legacyBankId();
    $("health-btn").disabled = state.healthLoading;
    updateAiSettingsLabels();
    updateSettingsTokenState();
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
    if (state.aiFilter !== null) {
      params.ai_id = state.aiFilter;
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
      const [overview, records, catalog] = await Promise.all([
        bridge.apiGet("overview"),
        requestRecords(),
        bridge.apiGet("ai-catalog"),
      ]);
      state.overview = overview;
      state.records = records;
      state.catalog = Array.isArray(catalog?.items) ? catalog.items : [];
      mergeCatalogWithProfiles(overview.ai_profiles || []);
      populateAiContextSelect();
      renderOverview();
      populateAiFilter();
      renderRecords();
      if (state.settingsOpen) {
        renderAiSettings();
      }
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
    $("settings-btn").addEventListener("click", () => openSettings());
    $("settings-close").addEventListener("click", () => closeSettings());
    $("settings-cancel").addEventListener("click", () => closeSettings());
    $("ai-settings-cancel").addEventListener("click", () => closeSettings());
    $("settings-form").addEventListener("submit", handleSettingsSave);
    $("ai-settings-form").addEventListener("submit", handleAiSettingsSave);
    $("settings-clear-token").addEventListener("change", updateSettingsTokenState);
    $("settings-modal").addEventListener("click", (event) => {
      if (event.target === $("settings-modal")) {
        closeSettings();
      }
    });
    $("settings-tab-ai").addEventListener("click", () => setSettingsTab("ai"));
    $("settings-tab-global").addEventListener("click", () => setSettingsTab("global"));
    $("ai-use-legacy").addEventListener("click", () => {
      const bank = legacyBankId();
      if (!bank) {
        return;
      }
      const input = $("ai-settings-bank");
      input.value = bank;
      input.focus();
      showAiSettingsError("");
    });
    $("ai-context").addEventListener("change", (event) => {
      state.selectedAiId = event.target.value || null;
      if (state.settingsOpen) {
        renderAiSettings();
      }
    });
    $("legacy-banner-settings").addEventListener("click", () => openSettings("ai"));
    $("legacy-banner-dismiss").addEventListener("click", () => {
      state.dismissedLegacyBankId = legacyBankId();
      renderLegacyBanner();
    });
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && state.settingsOpen) {
        closeSettings();
      }
    });

    $("filter-ai").addEventListener("change", async (event) => {
      const value = event.target.value;
      state.aiFilter = value === "__all__" ? null : value === "__legacy__" ? "" : value;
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
      updateButtons();
    });
  }

  async function init() {
    await bridge.ready();
    applyTranslations();
    bindEvents();
    updateButtons();
    await Promise.all([loadAll(), checkHealth()]);
  }

  init().catch((error) => {
    console.error(error);
    showNotice(t("notice.load_failed", "Failed to load console data."), true);
  });
}
