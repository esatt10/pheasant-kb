import type { ReactNode } from "react";
import { Button } from "../components/form";
import { useSession } from "../state/session";

export function ScopeLabel({ children, onOpen }: { children: ReactNode; onOpen?: () => void }) {
  const { dispatch } = useSession();
  return (
    <Button variant="plain"
      className="scope-pill__label scope-pill__open"
      onClick={() => {
        onOpen?.();
        dispatch({ type: "open-browser", source: null, path: "" });
      }}
    >
      {children}
    </Button>
  );
}
