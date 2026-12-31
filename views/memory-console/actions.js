import {
  $,
  bridge,
  fmt,
  hideNotice,
  legacyBankId,
  mergeCatalogWithProfiles,
  newUuidV7,
  populateAiContextSelect,
  selectedCatalogItem,
  showNotice,
  state,
  t,
  updateButtons,
} from "./core.js";
import {
  applySettingsTranslations,
  closeSettings,
  openSettings,
  renderAiSettings,
  setSettingsTab,
  showAiSettingsError,
  showSettingsError,
} from "./settings.js";
import {
  applyTranslations,
  populateAiFilter,
  renderCurrentRobotCard,
  renderHealth,
  renderLegacyBanner,
  renderOverview,
  renderRecords,
} from "./render.js";

// Data loading, save and sync actions, event binding and startup.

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
    hindsight_bank_id: $("settings-bank").value.trim(),
    sync_batch_chars: Number($("settings-batch").value),
    sync_daily_time: $("settings-daily").value,
    recall_memory_quantity: Number($("settings-recall-quantity").value),
    recall_max_tokens: Number($("settings-recall-tokens").value),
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
      t("ai_settings.no_selection", "Select a robot first."),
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
        user_nickname: $("ai-settings-user").value,
        llm_nickname: $("ai-settings-ai").value,
      });
    } else {
      result = await bridge.apiPost("ai-profiles", {
        platform_id: item.platform_id,
        platform_name: item.platform_name,
        bot_id: item.bot_id,
        bank_id: bank,
        user_nickname: $("ai-settings-user").value,
        llm_nickname: $("ai-settings-ai").value,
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

function formatConfigIssue(issue) {
  const code = String(issue?.code || "unknown");
  const params =
    issue?.params && typeof issue.params === "object" ? issue.params : {};
  return fmt(`config_check.issues.${code}`, params, issue?.message || code);
}

async function checkConfig() {
  try {
    const result = await bridge.apiGet("config-check");
    const issues = Array.isArray(result?.issues) ? result.issues : [];
    if (result?.ok !== false && issues.length === 0) {
      showNotice(t("config_check.ok", "Configuration check passed."));
      return;
    }
    if (issues.length === 0) {
      showNotice(
        t("config_check.error", "Configuration check failed. See the log for details."),
        true,
      );
      return;
    }
    const count = issues.length || 1;
    const details = issues
      .slice(0, 3)
      .map(formatConfigIssue)
      .join("；");
    const more =
      issues.length > 3
        ? fmt("config_check.more", { count: issues.length }, " (+{count})")
        : "";
    showNotice(
      fmt(
        "config_check.failed",
        { count, details: `${details}${more}` },
        "Configuration check found {count} issue(s): {details}",
      ),
      true,
    );
  } catch (error) {
    console.error(error);
    showNotice(
      t("config_check.error", "Configuration check failed. See the log for details."),
      true,
    );
  }
}

function bindEvents() {
  $("refresh-btn").addEventListener("click", async () => {
    await checkConfig();
    await loadAll();
    await checkHealth();
  });
  $("records-refresh-btn").addEventListener("click", () => loadAll());
  $("sync-btn").addEventListener("click", handleSync);
  $("health-btn").addEventListener("click", () => checkHealth(true));
  $("notice-close").addEventListener("click", hideNotice);
  $("settings-btn").addEventListener("click", () => openSettings());
  $("settings-close").addEventListener("click", () => closeSettings());
  $("settings-cancel").addEventListener("click", () => closeSettings());
  $("ai-settings-cancel").addEventListener("click", () => closeSettings());
  $("settings-form").addEventListener("submit", handleSettingsSave);
  $("ai-settings-form").addEventListener("submit", handleAiSettingsSave);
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
  $("ai-generate-bank").addEventListener("click", () => {
    const input = $("ai-settings-bank");
    if (input.disabled) {
      return;
    }
    input.value = newUuidV7();
    input.focus();
    showAiSettingsError("");
  });
  $("ai-context").addEventListener("change", (event) => {
    state.selectedAiId = event.target.value || null;
    renderCurrentRobotCard();
    if (state.settingsOpen) {
      renderAiSettings();
    }
  });
  $("current-robot-settings").addEventListener("click", () => openSettings("ai"));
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

export { init };
