import { bridge, showNotice, t } from "./core.js";
import { init } from "./actions.js";

if (!bridge) {
  document.body.textContent = "AstrBot plugin bridge is unavailable.";
} else {
  init().catch((error) => {
    console.error(error);
    showNotice(t("notice.load_failed", "Failed to load console data."), true);
  });
}
