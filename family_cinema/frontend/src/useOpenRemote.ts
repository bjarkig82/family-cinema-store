import { useLayoutEffect, useRef } from "react";
import { useNavigate } from "react-router-dom";

export function remotePath(sessionId: string) {
  return "/now-playing?" + new URLSearchParams({ session: sessionId });
}

export function useOpenRemote() {
  const navigate = useNavigate();
  const mounted = useRef(false);
  useLayoutEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);

  return (sessionId: string) => {
    if (mounted.current) {
      void navigate(remotePath(sessionId));
    }
  };
}
