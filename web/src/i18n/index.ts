import { createI18n } from "vue-i18n";
import * as common from "./messages/common";
import * as app from "./messages/app";
import * as tasks from "./messages/tasks";
import * as teams from "./messages/teams";
import * as conversations from "./messages/conversations";
import * as stores from "./messages/stores";

export type Locale = "en" | "zh-CN";
export const LOCALE_STORAGE_KEY = "codex-buddy.locale";

function initialLocale(): Locale {
  // Owner requirement: default English regardless of browser language;
  // only an explicit manual switch (persisted) changes it.
  try {
    return localStorage.getItem(LOCALE_STORAGE_KEY) === "zh-CN" ? "zh-CN" : "en";
  } catch {
    return "en";
  }
}

export const i18n = createI18n({
  legacy: false,
  locale: initialLocale(),
  fallbackLocale: "en",
  messages: {
    en: {
      ...common.en,
      ...app.en,
      ...tasks.en,
      ...teams.en,
      ...conversations.en,
      ...stores.en,
    },
    "zh-CN": {
      ...common.zhCN,
      ...app.zhCN,
      ...tasks.zhCN,
      ...teams.zhCN,
      ...conversations.zhCN,
      ...stores.zhCN,
    },
  },
});

export function setLocale(locale: Locale) {
  i18n.global.locale.value = locale;
  document.documentElement.lang = locale;
  try {
    localStorage.setItem(LOCALE_STORAGE_KEY, locale);
  } catch {
    // Persistence is best-effort; the in-session switch still applies.
  }
}

document.documentElement.lang = i18n.global.locale.value;

/** Translate outside components (stores/domain); reactive when read in a computed. */
export const t = i18n.global.t;
