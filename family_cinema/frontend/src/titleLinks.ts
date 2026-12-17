const titleParam = "family_cinema_title";
const panelPath = /^\/(?:(?:app|hassio\/ingress)\/)?(?:[\w-]+_)?family_cinema\/?$/;

export function isTitlePath(path: string) {
  const match = /^\/title\/(movie|tv)\/([1-9]\d*)$/.exec(path);
  return !!match && Number(match[2]) <= 2147483647;
}

function homeAssistantPanel() {
  try {
    const host = window.top;
    if (!host || host === window || !panelPath.test(host.location.pathname)) return;
    return { host, url: new URL(host.location.href) };
  } catch {
    // A cross-origin embed cannot access the host URL.
  }
}

export function appStoragePath() {
  const { pathname } = window.location;
  return homeAssistantPanel()?.url.pathname
    ?? (pathname.startsWith("/api/hassio_ingress/") ? "/api/hassio_ingress/" : pathname);
}

export function restoreTitleRoute() {
  if (window.location.hash) return;
  const path = homeAssistantPanel()?.url.searchParams.get(titleParam);
  if (path && isTitlePath(path)) {
    window.history.replaceState(window.history.state, "", "#" + path);
  }
}

export function syncTitleRoute(path: string) {
  const panel = homeAssistantPanel();
  if (!panel) return;
  const { host, url } = panel;
  const title = isTitlePath(path) ? path : null;
  if (url.searchParams.get(titleParam) === title) return;
  if (title) url.searchParams.set(titleParam, title);
  else url.searchParams.delete(titleParam);
  // The iframe router owns navigation history. Update the host's current URL for reloads.
  host.history.replaceState(host.history.state, "", url);
}

export function titleLink(path: string) {
  const panel = homeAssistantPanel();
  if (panel) {
    const url = new URL(panel.url.pathname, panel.url.origin);
    url.searchParams.set(titleParam, path);
    return url.href;
  }
  // An Ingress iframe URL depends on a session opened by the Home Assistant panel.
  if (window.location.pathname.startsWith("/api/hassio_ingress/")) return;
  const url = new URL(window.location.pathname, window.location.origin);
  url.hash = path;
  return url.href;
}
