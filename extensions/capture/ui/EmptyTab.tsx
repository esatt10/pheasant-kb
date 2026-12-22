import type { ReactNode } from "react";

export function EmptyTab({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="capture-empty" aria-label={title}>
      <h2>{title}</h2>
      {children}
    </section>
  );
}
