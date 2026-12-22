import { forwardRef, type ButtonHTMLAttributes, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { Button } from "../components/form";
import { Icon } from "./Icon";
import "./floating.css";

export type FloatingPlace = "top-left" | "top-right" | "bottom-left" | "bottom-right" | "bottom" | "top" | "inline";

interface ClusterProps {
  label: string;
  place?: FloatingPlace;
  direction?: "row" | "column";
  joined?: boolean;
  className?: string;
  children: ReactNode;
}

export function FloatingCluster({ label, place = "inline", direction = "row", joined = false, className, children }: ClusterProps) {
  const names = ["floating", `floating--${place}`, `floating--${direction}`, joined ? "floating--joined" : "", className ?? ""];
  return (
    <div className={names.filter(Boolean).join(" ")} role="group" aria-label={label}>
      {children}
    </div>
  );
}

interface ActionProps extends Omit<ButtonHTMLAttributes<HTMLButtonElement>, "aria-label" | "children"> {
  icon: string;
  label: string;
  text?: string;
  count?: number;
  active?: boolean;
  to?: string;
}

export const FloatingButton = forwardRef<HTMLButtonElement, ActionProps>(function FloatingButton(
  { icon, label, text, count, active = false, to, className, ...rest },
  ref,
) {
  const names = ["floating__button", text ? "floating__button--text" : "", active ? "floating__button--active" : "", className ?? ""]
    .filter(Boolean)
    .join(" ");
  const body = (
    <>
      <Icon name={icon} />
      {text ? <span className="floating__text">{text}</span> : null}
      {count ? <span className="floating__count" aria-hidden="true">{count > 99 ? "99+" : count}</span> : null}
    </>
  );
  const name = count ? `${label}, ${count}` : label;
  if (to) return <Link to={to} className={names} aria-label={name} title={label}>{body}</Link>;
  return (
    <Button variant="plain" {...rest} ref={ref} className={names} aria-label={name} title={label}>
      {body}
    </Button>
  );
});
