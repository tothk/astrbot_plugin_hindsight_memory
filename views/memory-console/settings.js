import {
  $,
  bridge,
  catalogItem,
  ensureCatalogItem,
  fmt,
  makeElement,
  platformShort,
  populateAiContextSelect,
  robotName,
  selectedCatalogItem,
  setText,
  showNotice,
  state,
  t,
  updateAiSettingsLabels,
  updateButtons,
  updateSettingsTokenState,
} from "./core.js";

// Settings modal state, rendering and lifecycle.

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

function applyAiSettingsTranslations() {
  setText("ai-settings-section-title", t("ai_settings.identity_title", "Selected AI"));
  setText("ai-settings-bank-label", t("ai_settings.bank_label", "Memory bank ID"));
  setText("ai-generate-bank-label", t("ai_settings.generate_bank", "Generate"));
  setText("ai-use-legacy-label", t("ai_settings.use_legacy", "Use legacy shared bank"));
  setText(
    "ai-settings-nicknames-title",
    t("ai_settings.nicknames_title", "Memory names"),
  );
  setText(
    "ai-settings-user-label",
    t("ai_settings.user_label", "User name (optional)"),
  );
  setText(
    "ai-settings-ai-label",
    t("ai_settings.ai_label", "AI name (optional)"),
  );
  setText(
    "ai-settings-nickname-note",
    t(
      "ai_settings.nickname_note",
      "Applies only to this robot's memories; leave blank to use recorded names.",
    ),
  );
  setText("ai-settings-note", t("ai_settings.note", ""));
  setText("ai-settings-cancel-label", t("ai_settings.cancel", "Close"));
  updateAiSettingsLabels();
}

function applySettingsTranslations() {
  setText("settings-tab-ai-label", t("ai_settings.tab", "AI memory bank"));
  setText("settings-tab-global-label", t("ai_settings.global_tab", "Global settings"));
  setText("settings-connection-title", t("settings.sections.connection", "Hindsight connection"));
  setText("settings-sync-title", t("settings.sections.sync", "Sync settings"));
  setText("settings-recall-title", t("settings.sections.recall", "Recall settings"));
  setText("settings-host-label", t("settings.fields.host", "Service address"));
  setText("settings-port-label", t("settings.fields.port", "Port"));
  setText("settings-bank-label", t("settings.fields.bank", "Legacy shared bank ID"));
  setText("settings-bank-note", t("settings.fields.bank_note", "Only used by legacy shared records"));
  setText("settings-token-label", t("settings.fields.token", "Auth token (optional)"));
  setText("settings-batch-label", t("settings.fields.batch", "Batch character limit"));
  setText("settings-daily-label", t("settings.fields.daily", "Daily catch-up time"));
  setText("settings-recall-quantity-label", t("settings.fields.recall_quantity", "Recall item cap"));
  setText("settings-recall-tokens-label", t("settings.fields.recall_tokens", "Recall token budget"));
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
  $("settings-token").value = "";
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
          "No robots are available. Configure a platform in AstrBot first.",
        ),
      ),
    );
    input.value = "";
    input.placeholder = t("ai_settings.bank_placeholder_new", "Leave blank to generate a UUIDv7");
    $("ai-settings-user").value = "";
    $("ai-settings-ai").value = "";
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
  $("ai-settings-user").value = item.user_nickname || "";
  $("ai-settings-ai").value = item.llm_nickname || "";
  appendSummaryRow(container, "ai_settings.name", "Robot name", robotName(item));
  appendSummaryRow(container, "ai_settings.platform", "Platform", platformShort(item));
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

export {
  applySettingsTranslations,
  closeSettings,
  openSettings,
  renderAiSettings,
  selectProfileContext,
  setSettingsTab,
  showAiSettingsError,
  showSettingsError,
};
