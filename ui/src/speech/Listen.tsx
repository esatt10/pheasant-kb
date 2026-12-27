import { Suspense, lazy } from "react";
import type { ListenProps } from "./ListenPlayer";

const ListenPlayer = lazy(() => import("./ListenPlayer"));

export function Listen(props: ListenProps) {
  return <Suspense fallback={null}><ListenPlayer {...props} /></Suspense>;
}
