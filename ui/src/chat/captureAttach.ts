import { useEffect } from "react";
import { useSearchParams } from "react-router-dom";
import { request } from "../api/client";
import { useSession } from "../state/session";

interface CaptureLocation {
  capture_id: string;
  source: string;
  path: string;
  title: string;
}

export function useCaptureAttach(): void {
  const [params, setParams] = useSearchParams();
  const { dispatch } = useSession();
  const capture = params.get("capture");
  useEffect(() => {
    if (!capture) return;
    setParams(
      (previous) => {
        const next = new URLSearchParams(previous);
        next.delete("capture");
        return next;
      },
      { replace: true },
    );
    void request<CaptureLocation>(`/captures/${encodeURIComponent(capture)}`)
      .then((row) => dispatch({ type: "set-path-scope", scope: { source: row.source, path: row.path, kind: "file" } }))
      .catch(() => undefined);
  }, [capture, dispatch, setParams]);
}
