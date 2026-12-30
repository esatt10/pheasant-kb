import { useState } from "react";
import { Link } from "react-router-dom";
import type { ArtifactWiki } from "../api/types";
import { Button } from "../components/form";

export const WIKI_SHOWN = 5;

export function WikiGroup({ wiki, searching }: { wiki: ArtifactWiki; searching: boolean }) {
  const [all, setAll] = useState(false);
  const shown = all ? wiki.pages : wiki.pages.slice(0, WIKI_SHOWN);
  const more = wiki.pages.length - shown.length;
  return (
    <section className="artifacts__group" aria-label="Wiki pages">
      <Link className="artifacts__group-head" to="/wiki" title="Open the wiki">
        <span>Wiki</span>
        <span className="muted small">
          {wiki.total} {wiki.total === 1 ? "page" : "pages"}{searching ? " found" : ""}
        </span>
      </Link>
      <ul className="artifacts__list">
        {shown.map((page) => (
          <li key={page.slug} className="artifacts__row">
            <Link className="artifacts__item" to={`/wiki?page=${encodeURIComponent(page.slug)}`}>
              <span className="artifacts__item-title">{page.title}</span>
              <span className="muted small">
                Wiki page · {page.documents} {page.documents === 1 ? "document" : "documents"}
              </span>
            </Link>
          </li>
        ))}
      </ul>
      {more > 0 ? (
        <Button size="small" variant="ghost" onClick={() => setAll(true)}>
          Show {more} more
        </Button>
      ) : null}
    </section>
  );
}
