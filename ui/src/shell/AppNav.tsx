import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { Link, useLocation } from "react-router-dom";
import { useSyncReturn } from "./useSyncReturn";
import { useActivity } from "../activity/ActivityProvider";
import { api } from "../api/client";
import { pollEvery } from "../api/polling";
import { preloadPage } from "./pages";
import { badge } from "../activity/model";
import { useBuilderAvailable, useUiExtensions } from "../extensions";
import { usePermissions } from "../state/permissions";
import { Icon } from "./Icon";
import { isCurrent, navigation, sections, type Place } from "./places";
import { Button } from "../components/form";

export function AppNav() {
  const extensions = useUiExtensions();
  const builder = useBuilderAvailable();
  const { can } = usePermissions();
  const { items } = useActivity();
  const location = useLocation();
  useSyncReturn();
  const [moreOpen, setMoreOpen] = useState(false);
  const [collapsed, setCollapsed] = useState(() => {
    try {
      return localStorage.getItem("pheasant.nav.collapsed") === "1";
    } catch {
      return false;
    }
  });
  const navRef = useRef<HTMLElement>(null);

  const { everywhere, primary, more } = navigation(extensions, can, builder === false ? ["builder"] : []);
  const activity = badge(items);
  const watched = useQuery({ queryKey: ["watches"], queryFn: () => api.watches(), refetchInterval: pollEvery(60_000), retry: false });
  const watchCount = (watched.data?.unread ?? 0) + (watched.data?.unread_notices ?? 0);
  const watchBadge = watchCount ? { count: watchCount, tone: "accent", noun: "new" } : undefined;
  const moreCurrent = more.some((place) => isCurrent(place, location.pathname));

  useEffect(() => {
    try {
      localStorage.setItem("pheasant.nav.collapsed", collapsed ? "1" : "0");
    } catch {
    }
  }, [collapsed]);
  useEffect(() => setMoreOpen(false), [location.key]);
  useEffect(() => {
    if (!moreOpen) return;
    const onPointer = (event: PointerEvent) => {
      if (!navRef.current?.contains(event.target as Node)) setMoreOpen(false);
    };
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setMoreOpen(false);
        navRef.current?.querySelector<HTMLButtonElement>(".appnav__more-btn")?.focus();
      }
    };
    document.addEventListener("pointerdown", onPointer);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("pointerdown", onPointer);
      document.removeEventListener("keydown", onKey);
    };
  }, [moreOpen]);

  return (
    <nav
      className={`appnav${moreOpen ? " appnav--more-open" : ""}${collapsed ? " appnav--collapsed" : " appnav--expanded"}`}
      aria-label="Main"
      ref={navRef}
    >
      <Button variant="plain"
        className="appnav__collapse"
        aria-label={collapsed ? "Expand navigation" : "Collapse navigation"}
        aria-expanded={!collapsed}
        onClick={() => setCollapsed((value) => !value)}
      >
        <span aria-hidden="true">{collapsed ? "›" : "‹"}</span>
      </Button>
      <ul className="appnav__primary">
        {everywhere.map((place) => (
          <li key={place.id} className="appnav__everywhere">
            <div className="appnav__section-title" aria-hidden="true">{place.section}</div>
            <PlaceLink place={place} current={isCurrent(place, location.pathname)} />
          </li>
        ))}
        {primary.map((place) => (
          <li key={place.id}>
            <PlaceLink
              place={place}
              current={isCurrent(place, location.pathname)}
              badge={place.id === "activity" ? activity : undefined}
            />
          </li>
        ))}
        <li className="appnav__more-item">
          <Button variant="plain"
            className={`appnav__link appnav__more-btn${moreCurrent ? " appnav__link--current" : ""}`}
            aria-expanded={moreOpen}
            aria-controls="appnav-more"
            onClick={() => setMoreOpen((open) => !open)}
          >
            <Icon name="more" />
            <span className="appnav__label">More</span>
          </Button>
        </li>
      </ul>
      <div id="appnav-more" className="appnav__more">
        {sections(more).map(({ section, places }) => (
          <div key={section} className="appnav__section" role="group" aria-label={section}>
            <div className="appnav__section-title">{section}</div>
            <ul>
              {places.map((place) => (
                <li key={place.id}>
                  <PlaceLink
                    place={place}
                    current={isCurrent(place, location.pathname)}
                    badge={place.id === "watches" ? watchBadge : undefined}
                  />
                </li>
              ))}
            </ul>
          </div>
        ))}
      </div>
    </nav>
  );
}

function PlaceLink({
  place,
  current,
  badge: count,
}: {
  place: Place;
  current: boolean;
  badge?: { count: number; tone: string; noun?: string };
}) {
  return (
    <Link
      to={place.to}
      className={`appnav__link${current ? " appnav__link--current" : ""}`}
      aria-current={current ? "page" : undefined}
      title={place.label}
      onPointerEnter={() => preloadPage(place.to)}
      onFocus={() => preloadPage(place.to)}
    >
      <span className="appnav__icon">
        <Icon name={place.icon} />
        {count && count.tone !== "none" ? (
          <span className={`appnav__badge appnav__badge--${count.tone}`} aria-hidden="true">
            {count.count || ""}
          </span>
        ) : null}
      </span>
      <span className="appnav__label">{place.label}</span>
      {place.id === "builder" && <span className="appnav__short-name" aria-hidden="true">Build</span>}
      {count && count.count ? <span className="visually-hidden">, {count.count} {count.noun ?? "running"}</span> : null}
    </Link>
  );
}
