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

export function useBrowseState<T>(initial: T) {
  const entries = useBrowseEntries();
  const { key } = useLocation();
  // Browse routes remount for a new history entry even when the pathname matches.
  const [value, setValue] = useState(() => (entries.get(key)?.controls as T | undefined) ?? initial);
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
  const { key, pathname, search, hash } = useLocation();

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
  const { key } = useLocation();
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
  }, [position, ready]);
}
