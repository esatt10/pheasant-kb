import { useNavigate } from "react-router-dom";
import { useAim } from "../agent/aim";
import { Button } from "../components/form";
import { useSession } from "../state/session";
import type { FindingPage } from "./api";

export function PageLinks({ pages }: { pages: FindingPage[] }) {
  const { dispatch } = useSession();
  const navigate = useNavigate();
  const { open } = useAim();
  if (!pages.length) return null;
  return (
    <ul className="findings__pages" aria-label="Evidence">
      {pages.map((page) => (
        <li key={`${page.source}/${page.path}`}>
          <Button
            variant="plain"
            className="findings__page"
            title={`Open ${page.path} in ${page.source}`}
            onClick={() => {
              open();
              dispatch({ type: "open-file", file: { source: page.source, path: page.path, passage: page.quote ?? null } });
              navigate("/");
            }}
          >
            {page.path}
          </Button>
          {page.quote ? <span className="muted small"> “{page.quote}”</span> : null}
        </li>
      ))}
    </ul>
  );
}
