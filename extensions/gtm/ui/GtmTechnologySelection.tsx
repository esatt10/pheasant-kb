import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { gtmApi } from "./api";
import type { GtmTechnologyKind, GtmTechnologySelection as Selection, GtmTechnologyTier } from "./types";

/** The whole catalog, which a request leaves unset. */
export const allTechnologies: Selection = {
  tiers: ["core", "extended"], kinds: ["product", "practice"],
  families: [], exclude_families: [], include: [], exclude: [],
};

export function technologySelection(value: unknown): Selection {
  const given = (value ?? {}) as Partial<Selection>;
  return { ...allTechnologies, ...given };
}

/** ``null`` when nothing is narrowed, so the request keeps the default. */
export function selectionPayload(value: Selection): Selection | null {
  const narrowed = value.tiers.length < 2 || value.kinds.length < 2 || value.families.length > 0
    || value.exclude_families.length > 0 || value.include.length > 0 || value.exclude.length > 0;
  return narrowed ? value : null;
}

const TIERS: { id: GtmTechnologyTier; label: string }[] = [
  { id: "core", label: "Curated catalog" },
  { id: "extended", label: "Extended catalog (O*NET)" },
];
const KINDS: { id: GtmTechnologyKind; label: string }[] = [
  { id: "product", label: "Products" },
  { id: "practice", label: "Practices and methods" },
];

function toggled<T>(list: T[], item: T, on: boolean): T[] {
  return on ? [...new Set([...list, item])] : list.filter((entry) => entry !== item);
}

export function GtmTechnologySelection({ value, onChange }: {
  value: Selection;
  onChange: (selection: Selection) => void;
}) {
  const catalog = useQuery({ queryKey: ["gtm-technologies"], queryFn: gtmApi.gtmTechnologyFamilies, staleTime: Infinity });
  const [open, setOpen] = useState<string | null>(null);
  const [filter, setFilter] = useState("");
  const families = catalog.data?.families ?? [];
  const narrowed = selectionPayload(value) !== null;
  const familyOn = (id: string) => (value.families.length === 0 || value.families.includes(id))
    && !value.exclude_families.includes(id);
  return <details>
    <summary>Technologies to look for{narrowed ? " (narrowed)" : ""}</summary>
    <div className="gtm-technology-selection">
      <fieldset className="field">
        <legend>Catalogs</legend>
        {TIERS.map((tier) => <label key={tier.id} className="checkbox">
          <input type="checkbox" checked={value.tiers.includes(tier.id)}
            disabled={value.tiers.length === 1 && value.tiers.includes(tier.id)}
            onChange={(event) => onChange({ ...value, tiers: toggled(value.tiers, tier.id, event.target.checked) })} />
          {tier.label}{catalog.data ? ` · ${catalog.data.totals[tier.id].toLocaleString()}` : ""}
        </label>)}
        {KINDS.map((kind) => <label key={kind.id} className="checkbox">
          <input type="checkbox" checked={value.kinds.includes(kind.id)}
            disabled={value.kinds.length === 1 && value.kinds.includes(kind.id)}
            onChange={(event) => onChange({ ...value, kinds: toggled(value.kinds, kind.id, event.target.checked) })} />
          {kind.label}
        </label>)}
      </fieldset>
      <fieldset className="field">
        <legend>Families</legend>
        <span className="muted small">
          {value.families.length ? `${value.families.length} selected` : "All families"}
          {" · "}
          <button type="button" className="btn btn--ghost btn--small" onClick={() => onChange(allTechnologies)}>Reset</button>
        </span>
        {catalog.isError ? <span className="error small">The technology catalog could not be loaded.</span> : null}
        <ul className="gtm-technology-families">
          {families.map((family) => {
            const count = value.tiers.reduce((sum, tier) => sum + family.counts[tier], 0);
            return <li key={family.id}>
              <label className="checkbox">
                <input type="checkbox" checked={familyOn(family.id)} onChange={(event) => {
                  const on = event.target.checked;
                  if (value.families.length === 0 && !on) {
                    onChange({ ...value, exclude_families: toggled(value.exclude_families, family.id, true) });
                  } else if (value.families.length === 0) {
                    onChange({ ...value, exclude_families: toggled(value.exclude_families, family.id, false) });
                  } else {
                    onChange({ ...value, families: toggled(value.families, family.id, on) });
                  }
                }} />
                {family.label} <span className="muted small">{count.toLocaleString()}</span>
              </label>
              <button type="button" className="btn btn--ghost btn--small" aria-expanded={open === family.id}
                onClick={() => { setOpen(open === family.id ? null : family.id); setFilter(""); }}>
                {open === family.id ? "hide" : "examples"}
              </button>
              {value.families.length === 0 ? null : <button type="button" className="btn btn--ghost btn--small"
                onClick={() => onChange({ ...value, families: [family.id], exclude_families: [] })}>only</button>}
              {open === family.id ? <FamilyTechnologies family={family.id} filter={filter} onFilter={setFilter}
                value={value} familyOn={familyOn(family.id)} onChange={onChange} /> : null}
            </li>;
          })}
        </ul>
      </fieldset>
      {catalog.data ? <p className="muted small">
        The extended catalog includes information from the{" "}
        <a href={catalog.data.sources.extended.url} target="_blank" rel="noreferrer">O*NET 31.0 Database</a>{" "}
        by USDOL/ETA, used under{" "}
        <a href={catalog.data.sources.extended.license_url} target="_blank" rel="noreferrer">CC BY 4.0</a>
        {" "}and modified by Pheasant. USDOL/ETA has not approved, endorsed, or tested these modifications.
      </p> : null}
    </div>
  </details>;
}

function FamilyTechnologies({ family, filter, onFilter, value, familyOn, onChange }: {
  family: string;
  filter: string;
  onFilter: (text: string) => void;
  value: Selection;
  familyOn: boolean;
  onChange: (selection: Selection) => void;
}) {
  const page = useQuery({
    queryKey: ["gtm-technologies", family, filter],
    queryFn: () => gtmApi.gtmTechnologies(family, filter),
    staleTime: Infinity,
  });
  const rows = (page.data?.technologies ?? []).filter((row) => value.tiers.includes(row.tier) && value.kinds.includes(row.kind));
  const checked = (name: string) => value.include.includes(name)
    || (familyOn && !value.exclude.includes(name));
  return <div className="gtm-technology-examples">
    <input className="text-input" value={filter} placeholder="Filter this family" onChange={(event) => onFilter(event.target.value)} />
    {page.isLoading ? <span className="muted small">Loading…</span> : null}
    <ul>
      {rows.map((row) => <li key={row.name}>
        <label className="checkbox" title={row.aliases.join(", ")}>
          <input type="checkbox" checked={checked(row.name)} onChange={(event) => {
            const on = event.target.checked;
            const include = familyOn ? value.include.filter((name) => name !== row.name) : toggled(value.include, row.name, on);
            const exclude = familyOn ? toggled(value.exclude, row.name, !on) : value.exclude.filter((name) => name !== row.name);
            onChange({ ...value, include, exclude });
          }} />
          {row.name}{row.tier === "extended" ? <span className="muted small"> · O*NET</span> : null}
        </label>
      </li>)}
    </ul>
    {page.data && page.data.total > page.data.technologies.length
      ? <span className="muted small">Showing {page.data.technologies.length} of {page.data.total.toLocaleString()}. Filter to find others.</span>
      : null}
  </div>;
}
