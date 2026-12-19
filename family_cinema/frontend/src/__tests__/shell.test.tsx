// @vitest-environment jsdom
import { mount, screen } from "./fixture";
import { describe, expect, it } from "vitest";
import { resolveTheme } from "../theme";

describe("theme precedence", () => {
  it("explicit overrides beat HA", () => {
    expect(resolveTheme("dark", "light", "light")).toBe("dark");
    expect(resolveTheme("light", "dark", "dark")).toBe("light");
    expect(resolveTheme("system", "dark", "light")).toBe("light");
  });
  it("auto prefers HA and otherwise system", () => {
    expect(resolveTheme("auto", "dark", "light")).toBe("dark");
    expect(resolveTheme("auto", undefined, "light")).toBe("light");
  });
});

describe("API base", () => {
  it("preserves a nested ingress path and rejects external paths", async () => {
    const { apiFetch } = await import("../api/client");
    const { vi } = await import("vitest");
    window.history.replaceState(
      {},
      "",
      "/api/hassio_ingress/fake-session/#/watchlist",
    );
    const fetchStub = vi.fn(
      async (_url: URL) => new Response(JSON.stringify({ status: "ok" })),
    );
    vi.stubGlobal("fetch", fetchStub);
    try {
      expect(await apiFetch("/api/health")).toEqual({ status: "ok" });
      expect(fetchStub.mock.calls[0][0].toString()).toBe(
        new URL(
          "/api/hassio_ingress/fake-session/api/health",
          window.location.href,
        ).href,
      );
      await expect(
        apiFetch("https://example.invalid/api/health"),
      ).rejects.toThrow("Invalid API path");
      await expect(apiFetch("../api/health")).rejects.toThrow(
        "Invalid API path",
      );
      expect(fetchStub).toHaveBeenCalledTimes(1);
    } finally {
      vi.unstubAllGlobals();
      window.history.replaceState({}, "", "/");
    }
  });
});

describe("Ingress navigation", () => {
  it("loads a linked title and navigates each household view under the same session", async () => {
    const { fireEvent, cleanup } = await import("@testing-library/react");
    const { vi } = await import("vitest");
    window.history.replaceState({}, "", "/api/hassio_ingress/fake-session/#/");
    try {
      mount("/");
      fireEvent.click((await screen.findAllByRole("link", { name: /Test movie/ }))[0]);
      expect(
        await screen.findByRole("heading", { name: "Test movie" }),
      ).toBeTruthy();
      for (const label of [
        "Watchlist",
        "Watch history",
        "Downloads",
        "Local library",
        "Settings",
        "Discover",
      ]) {
        fireEvent.click(screen.getByRole("link", { name: label }));
        expect(
          await screen.findByRole("heading", { name: label }),
        ).toBeTruthy();
        expect(window.location.pathname).toBe(
          "/api/hassio_ingress/fake-session/",
        );
      }
      expect(document.documentElement.dataset.theme).toBe("dark");
    } finally {
      cleanup();
      vi.unstubAllGlobals();
      window.history.replaceState({}, "", "/");
    }
  });
});
