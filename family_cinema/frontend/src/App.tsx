import { useEffect, useState } from "react";
import {
  HashRouter,
  Link,
  NavLink,
  Route,
  Routes,
  useLocation,
} from "react-router-dom";
import { ImportMonitor, useImportOperation } from "./api/useImportOperation";
import { useResource } from "./api/useResource";
import { BrowseHistory, useResetScroll } from "./browseHistory";
import { resolveTheme, embeddingTheme, type Theme } from "./theme";
import { syncTitleRoute } from "./titleLinks";
import type { PublicSettings } from "./types";
import { Icon, Loading, Notice, type IconName } from "./components/ui";
import { createPlexCache } from "./components/PlexDirectCast";
import Discover from "./pages/Discover";
import TitleDetails from "./pages/TitleDetails";
import Watchlist from "./pages/Watchlist";
import WatchHistory from "./pages/WatchHistory";
import Downloads from "./pages/Downloads";
import Library from "./pages/Library";
import NowPlaying from "./pages/NowPlaying";
import Settings from "./pages/Settings";

const nav: [string, string, IconName][] = [
  ["/", "Discover", "discover"],
  ["/watchlist", "Watchlist", "watchlist"],
  ["/history", "Watch history", "history"],
  ["/library", "Local library", "library"],
  ["/downloads", "Downloads", "downloads"],
  ["/now-playing", "Now Playing", "cast"],
  ["/settings", "Settings", "settings"],
];
function Shell({ isAdmin, canManageAgeLimits, profileScope }: {
  isAdmin: boolean; canManageAgeLimits: boolean; profileScope: string;
}) {
  const [plexCache] = useState(() => createPlexCache(profileScope));
  const [pollSync, setPollSync] = useState(false);
  const settings = useResource<PublicSettings>("settings", pollSync ? 4000 : 0);
  const location = useLocation();
  useResetScroll();
  const commonSense = settings.data?.common_sense_media;
  useEffect(() => {
    setPollSync(commonSense?.status === "pending" ||
      (isAdmin && location.pathname === "/settings" && !!settings.data?.provider_keys.common_sense_media));
  }, [commonSense?.status, isAdmin, location.pathname, settings.data?.provider_keys.common_sense_media]);
  const importOperation = useImportOperation();
  const [system, setSystem] = useState<Theme>(() =>
    matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light",
  );
  const [host, setHost] = useState(embeddingTheme);
  useEffect(() => {
    const query = matchMedia("(prefers-color-scheme: dark)");
    const update = () => {
      setSystem(query.matches ? "dark" : "light");
      setHost(embeddingTheme());
    };
    query.addEventListener("change", update);
    const observer = new MutationObserver(update);
    try {
      if (window.frameElement) {
        observer.observe(window.frameElement.ownerDocument.documentElement, {
          attributes: true,
        });
        observer.observe(window.frameElement, { attributes: true });
      }
    } catch {
      /* Cross-origin Ingress uses the system fallback. */
    }
    return () => {
      query.removeEventListener("change", update);
      observer.disconnect();
    };
  }, []);
  useEffect(() => {
    document.documentElement.dataset.theme = resolveTheme(
      settings.data?.theme ?? "auto",
      host,
      system,
    );
  }, [settings.data?.theme, host, system]);
  useEffect(() => {
    syncTitleRoute(location.pathname);
  }, [location.pathname]);
  return (
    <div className="shell">
      {importOperation.entries.filter(entry => entry.id !== importOperation.transferring).map((entry) => (
        <ImportMonitor
          key={entry.id + ":" + entry.attempt + ":" + entry.revision}
          attempt={entry.attempt}
          id={entry.id}
          manual={entry.manual}
          rejected={entry.rejected}
          onObservation={importOperation.onObservation}
        />
      ))}
      <a
        className="skip"
        href="#main-content"
        onClick={(e) => {
          e.preventDefault();
          document.getElementById("main-content")?.focus();
        }}
      >
        Skip to content
      </a>
      <aside className="sidebar">
        <div className="brand">
          <Icon name="cinema" />
          <div>
            Family Cinema<small>A Home Assistant companion</small>
          </div>
        </div>
        <div className="connection">
          <Icon name="home" />
          <span>
            Household library<small>Home Assistant</small>
          </span>
        </div>
        <nav aria-label="Main navigation">
          {nav.filter(([path]) => isAdmin || path !== "/settings").map(([path, label, icon]) => (
            <NavLink
              key={path}
              to={path}
              end={path === "/"}
              className={({ isActive }) =>
                isActive ||
                (path === "/" && location.pathname.startsWith("/title/"))
                  ? "active"
                  : ""
              }
            >
              <Icon name={icon} />
              {label}
            </NavLink>
          ))}
        </nav>
      </aside>
      <main id="main-content" tabIndex={-1}>
        <Notice message={settings.error} retry={settings.reload} />
        <Routes>
          <Route
            path="/"
            element={
              <Discover
                key={location.key}
                configured={settings.data?.provider_keys.tmdb}
                ageFilterAvailable={commonSense?.has_editorial_ages}
                preferred={settings.data?.preferred_receiver}
              />
            }
          />
          <Route
            path="/title/:kind/:id"
            element={
              <TitleDetails
                key={location.pathname}
                plexCache={plexCache}
                preferred={settings.data?.preferred_receiver}
              />
            }
          />
          <Route path="/watchlist" element={<Watchlist key={location.key} />} />
          <Route path="/history" element={<WatchHistory key={location.key} preferred={settings.data?.preferred_receiver} />} />
          <Route path="/now-playing" element={<NowPlaying key={location.key} />} />
          <Route
            path="/downloads"
            element={
              <Downloads
                isAdmin={isAdmin}
                operation={importOperation}
                preferred={settings.data?.preferred_receiver}
              />
            }
          />
          <Route
            path="/library"
            element={
              <Library
                key={location.key}
                isAdmin={isAdmin}
                publishedVersion={importOperation.publishedVersion}
                preferred={settings.data?.preferred_receiver}
              />
            }
          />
          {isAdmin && <Route
            path="/settings"
            element={
                <Settings settings={settings.data} loading={settings.loading} reload={settings.reload} canManageAgeLimits={canManageAgeLimits} />
            }
          />}
          <Route
            path="*"
            element={
              <section>
                <h1>Page not found</h1>
                <Link to="/">Back to Discover</Link>
              </section>
            }
          />
        </Routes>
      </main>
    </div>
  );
}
function SignedInShell() {
  const profile = useResource<{
    id: string;
    is_admin: boolean;
    age_limit?: number;
    can_manage_age_limits?: boolean;
  }>("profile", 15000);
  useEffect(() => {
    window.addEventListener("focus", profile.reload);
    return () => window.removeEventListener("focus", profile.reload);
  }, [profile.reload]);
  if (profile.error || !profile.data) {
    return <main id="main-content">
      {profile.error ? <Notice message={profile.error} retry={profile.reload} /> : <Loading />}
    </main>;
  }
  const profileScope = `${profile.data.id}:${profile.data.is_admin}:${profile.data.age_limit ?? ""}`;
  return (
    <BrowseHistory key={profileScope}>
      <Shell profileScope={profileScope} isAdmin={profile.data.is_admin}
        canManageAgeLimits={profile.data.is_admin && profile.data.can_manage_age_limits !== false} />
    </BrowseHistory>
  );
}
export default function App() {
  return (
    <HashRouter>
      <SignedInShell />
    </HashRouter>
  );
}
