// Shared state, DOM helpers, labels, catalog helpers and button state.

const bridge = window.AstrBotPluginView;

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

function newUuidV7() {
  const bytes = new Uint8Array(16);
  crypto.getRandomValues(bytes);
  const timestamp = BigInt(Date.now());
  bytes[0] = Number((timestamp >> 40n) & 0xffn);
  bytes[1] = Number((timestamp >> 32n) & 0xffn);
  bytes[2] = Number((timestamp >> 24n) & 0xffn);
  bytes[3] = Number((timestamp >> 16n) & 0xffn);
  bytes[4] = Number((timestamp >> 8n) & 0xffn);
  bytes[5] = Number(timestamp & 0xffn);
  bytes[6] = (bytes[6] & 0x0f) | 0x70;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  const hex = Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0"));
  return [
    hex.slice(0, 4).join(""),
    hex.slice(4, 6).join(""),
    hex.slice(6, 8).join(""),
    hex.slice(8, 10).join(""),
    hex.slice(10, 16).join(""),
  ].join("-");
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

function robotName(item) {
  return item?.platform_id || item?.bot_id || "—";
}

function profileAsCatalogItem(profile) {
  return {
    ai_id: profile.ai_id,
    platform_id: profile.platform_id || "",
    platform_name: profile.platform_name || profile.platform_id || "",
    bot_id: profile.bot_id || "",
    account_hint: "",
    has_profile: true,
    bank_id: profile.bank_id || "",
    bank_confirmed: Boolean(profile.bank_confirmed),
    user_nickname: profile.user_nickname || "",
    llm_nickname: profile.llm_nickname || "",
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
    item.user_nickname = profile.user_nickname || "";
    item.llm_nickname = profile.llm_nickname || "";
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

function legacyAssigned() {
  const bankId = legacyBankId();
  return Boolean(
    bankId &&
      (state.overview?.ai_profiles || []).some((profile) => profile.bank_id === bankId),
  );
}

function contextOptionLabel(item) {
  const parts = [robotName(item), platformShort(item)];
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
    select.add(new Option(t("context.placeholder", "No robots found"), ""));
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
  tokenInput.placeholder = configured
    ? t("settings.fields.token_placeholder_keep", "Leave blank to keep the current token")
    : t("settings.fields.token_placeholder_set", "Entering a value replaces the current token");
  tokenInput.disabled = state.settingsSaving;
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
  $("records-refresh-btn").disabled = state.loading;
  $("sync-btn").disabled = state.syncing;
  $("settings-btn").disabled = state.settingsLoading || state.settingsSaving || state.aiSettingsSaving;
  $("settings-save").disabled =
    state.settingsSaving || state.settingsLoading || !state.settingsData;
  $("settings-cancel").disabled = state.settingsSaving;
  $("settings-tab-ai").disabled = state.settingsSaving || state.aiSettingsSaving;
  $("settings-tab-global").disabled = state.settingsSaving || state.aiSettingsSaving;
  $("ai-settings-bank").disabled = !item || state.aiSettingsSaving;
  $("ai-settings-user").disabled = !item || state.aiSettingsSaving;
  $("ai-settings-ai").disabled = !item || state.aiSettingsSaving;
  $("ai-settings-save").disabled = !item || state.aiSettingsSaving;
  $("ai-settings-cancel").disabled = state.aiSettingsSaving;
  $("current-robot-settings").disabled = !item;
  $("ai-use-legacy").disabled = !item || state.aiSettingsSaving || !legacyBankId();
  const legacyAssignedNow = legacyAssigned();
  const legacyAction = $("ai-use-legacy").closest(".inline-actions");
  if (legacyAction) {
    legacyAction.hidden = legacyAssignedNow;
  }
  const legacyField = $("settings-bank").closest(".field");
  if (legacyField) {
    legacyField.hidden = legacyAssignedNow;
  }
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

export {
  $,
  bridge,
  catalogItem,
  contextOptionLabel,
  ensureCatalogItem,
  fmt,
  formatTime,
  hideNotice,
  legacyBankId,
  legacyAssigned,
  makeElement,
  mergeCatalogWithProfiles,
  newUuidV7,
  platformShort,
  populateAiContextSelect,
  profileAsCatalogItem,
  robotName,
  selectedCatalogItem,
  setText,
  showNotice,
  state,
  statusKey,
  statusLabel,
  t,
  updateAiSettingsLabels,
  updateButtons,
  updateSettingsTokenState,
};
