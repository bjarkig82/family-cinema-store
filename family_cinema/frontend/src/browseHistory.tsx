import { createContext, useContext, useLayoutEffect, useRef, useState, type MouseEvent, type ReactNode } from "react";
import { Link, useLocation, useNavigate, useNavigationType, type LinkProps } from "react-router-dom";
import { Icon } from "./components/ui";

type BrowsePosition = {
  path: string;
  item: string;
  top: number;
  scroll: number;
};

type BrowseEntry = {
  controls?: unknown;
  position?: BrowsePosition;
};

const BrowseEntries = createContext<Map<string, BrowseEntry> | null>(null);

function useBrowseEntries() {
  const entries = useContext(BrowseEntries);
  if (!entries) throw new Error("Browse history requires a BrowseHistory provider.");
  return entries;
}

export function BrowseHistory({ children }: { children: ReactNode }) {
  const [entries] = useState(() => new Map<string, BrowseEntry>());
  useLayoutEffect(() => {
    const previous = window.history.scrollRestoration;
    window.history.scrollRestoration = "manual";
    return () => { window.history.scrollRestoration = previous; };
  }, []);
  return <BrowseEntries.Provider value={entries}>{children}</BrowseEntries.Provider>;
}

// Hash history gives every entry without history state the key "default", so
// the route is part of the entry key: pages never read each other's controls.
function entryKey({ pathname, search, key }: { pathname: string; search: string; key: string }) {
  return pathname + search + "|" + key;
}

function useEntryKey() {
  return entryKey(useLocation());
}

function sameShape<T>(value: unknown, initial: T): value is T {
  if (value === undefined || value === null) return false;
  if (Array.isArray(initial) || Array.isArray(value)) return Array.isArray(initial) && Array.isArray(value);
  if (typeof value !== typeof initial) return false;
  if (typeof initial !== "object" || initial === null) return true;
  const restored = value as Record<string, unknown>;
  return Object.entries(initial).every(([name, start]) =>
    name in restored && typeof restored[name] === typeof start &&
    Array.isArray(restored[name]) === Array.isArray(start));
}

export function useBrowseState<T>(initial: T) {
  const entries = useBrowseEntries();
  const key = useEntryKey();
  // Browse routes remount for a new history entry even when the pathname matches.
  const [value, setValue] = useState(() => {
    const restored = entries.get(key)?.controls;
    return sameShape(restored, initial) ? restored : initial;
  });
  useLayoutEffect(() => {
    entries.set(key, { ...entries.get(key), controls: value });
  }, [entries, key, value]);
  return [value, setValue] as const;
}

function isSameTabClick(event: MouseEvent<HTMLAnchorElement>) {
  return !event.defaultPrevented && event.button === 0 &&
    !event.altKey && !event.ctrlKey && !event.metaKey && !event.shiftKey;
}

function scrollRoot() {
  return document.scrollingElement ?? document.documentElement;
}

export function BrowseTitleLink({ to, item = to, ...props }: Pick<LinkProps, "children" | "className" | "aria-label"> & {
  to: string;
  item?: string;
}) {
  const entries = useBrowseEntries();
  const location = useLocation();
  const { pathname, search, hash } = location;
  const key = entryKey(location);

  function rememberPosition(event: MouseEvent<HTMLAnchorElement>) {
    if (!isSameTabClick(event)) return;
    entries.set(key, {
      ...entries.get(key),
      position: {
        path: pathname + search + hash,
        item,
        top: event.currentTarget.getBoundingClientRect().top,
        scroll: scrollRoot().scrollTop,
      },
    });
  }

  return <Link {...props} to={to} state={{ browseKey: key }} data-browse-title={item} onClick={rememberPosition} />;
}

export function TitleBackLink() {
  const entries = useBrowseEntries();
  const { state } = useLocation();
  const navigate = useNavigate();
  const path = typeof state?.browseKey === "string" ? entries.get(state.browseKey)?.position?.path : undefined;

  return (
    <Link className="back" to={path ?? "/"} onClick={event => {
      if (!path || !isSameTabClick(event)) return;
      event.preventDefault();
      navigate(-1);
    }}>
      <Icon name="back" />
      {path && path !== "/" ? "Back" : "Back to Discover"}
    </Link>
  );
}

function useReturnPosition() {
  const entries = useBrowseEntries();
  const key = useEntryKey();
  const navigation = useNavigationType();
  return navigation === "POP" ? entries.get(key)?.position : undefined;
}

export function useResetScroll() {
  const { key } = useLocation();
  const position = useReturnPosition();
  useLayoutEffect(() => {
    if (!position) scrollRoot().scrollTop = 0;
  }, [key, position]);
}

export function useRestoreBrowsePosition(ready: boolean) {
  const position = useReturnPosition();
  const restored = useRef<BrowsePosition>(undefined);
  useLayoutEffect(() => {
    if (!ready || !position || restored.current === position) return;
    restored.current = position;
    const link = Array.from(document.querySelectorAll<HTMLAnchorElement>("[data-browse-title]"))
      .find(link => link.dataset.browseTitle === position.item);
    const root = scrollRoot();
    root.scrollTop = link ? root.scrollTop + link.getBoundingClientRect().top - position.top : position.scroll;
    link?.focus({ preventScroll: true });
    // A card deep in a sideways row: bring it back into its row without moving the page.
    link?.scrollIntoView?.({ block: "nearest", inline: "nearest" });
  }, [position, ready]);
}
