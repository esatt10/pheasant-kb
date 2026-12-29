import { Link } from "react-router-dom";

export function WikiLink({ page }: { page: { slug: string; title: string; summary?: string } }) {
  return (
    <p className="small">
      {page.summary ? `${page.summary} ` : ""}
      <Link to={`/wiki?page=${encodeURIComponent(page.slug)}`}>Open the wiki page on {page.title}</Link>
    </p>
  );
}
