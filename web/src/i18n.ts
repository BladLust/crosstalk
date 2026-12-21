import React, { createContext, useContext } from "react";

export type Language = "zh" | "en";

const STORAGE_KEY = "crosstalk.language";

export function normalizeLanguage(raw: unknown): Language {
  if (typeof raw === "string") {
    const v = raw.trim().toLowerCase();
    if (v === "en" || v.startsWith("en-") || v.startsWith("en_")) return "en";
    if (v === "zh" || v.startsWith("zh-") || v.startsWith("zh_")) return "zh";
  }
  return "zh";
}

export function readStoredLanguage(): Language {
  if (typeof window === "undefined") return "zh";
  try {
    const v = window.localStorage.getItem(STORAGE_KEY);
    if (v) return normalizeLanguage(v);
  } catch {
    // Ignore storage restriction
  }
  return "zh";
}

export function writeStoredLanguage(lang: Language): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(STORAGE_KEY, lang);
  } catch {
    // Ignore storage restriction
  }
}

export const I18nContext = createContext<Language>("zh");

export const I18nProvider: React.FC<{ lang: Language; children: React.ReactNode }> = ({
  lang,
  children,
}) => React.createElement(I18nContext.Provider, { value: lang }, children);

export function useLanguage(): Language {
  return useContext(I18nContext);
}

export function tr(lang: Language, zh: string, en: string): string {
  return lang === "en" ? en : zh;
}
