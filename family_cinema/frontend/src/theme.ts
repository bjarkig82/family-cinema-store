export type Theme = "light" | "dark";
export type ThemeOverride = Theme | "auto" | "system";
export function resolveTheme(
  override: ThemeOverride,
  haTheme: Theme | undefined,
  systemTheme: Theme,
): Theme {
  if (override === "light" || override === "dark") return override;
  return override === "auto" && haTheme ? haTheme : systemTheme;
}
// Use the standard, unambiguous color-scheme exposed by the embedding frame.
// No private Home Assistant frontend objects or Ingress token are accessed.
export function embeddingTheme(): Theme | undefined {
  try {
    const frame = window.frameElement;
    const value =
      frame?.ownerDocument.defaultView?.getComputedStyle(frame).colorScheme;
    if (value === "dark" || value === "light") return value;
  } catch {
    /* Cross-origin embedding can restrict frame access. */
  }
}
