import { forwardRef, type ButtonHTMLAttributes } from "react";
import { cx } from "./cx";

type Native = Omit<ButtonHTMLAttributes<HTMLButtonElement>, "aria-label" | "aria-labelledby">;

interface Shared extends Native {
  pending?: boolean;
  size?: "normal" | "small";
}

interface TextButtonProps extends Shared {
  variant?: "primary" | "secondary" | "ghost" | "danger" | "plain";
  "aria-label"?: string;
  "aria-labelledby"?: string;
}

type Labelled = { "aria-label": string; "aria-labelledby"?: string } | { "aria-labelledby": string; "aria-label"?: string };

type IconButtonProps = Shared & { variant: "icon" } & Labelled;

export type ButtonProps = TextButtonProps | IconButtonProps;

const VARIANT_CLASS: Record<string, string> = {
  primary: "btn--primary",
  secondary: "",
  ghost: "btn--ghost",
  danger: "btn--danger",
  icon: "btn--icon",
  plain: "",
};

export const Button = forwardRef<HTMLButtonElement, ButtonProps>(function Button(props, ref) {
  const { variant = "secondary", pending = false, size = "normal", className, children, disabled, type = "button", ...rest } = props;
  return (
    <button
      {...rest}
      ref={ref}
      type={type}
      disabled={disabled || pending}
      aria-busy={pending || undefined}
      className={cx(variant !== "plain" && "btn", "form-control", VARIANT_CLASS[variant], variant !== "plain" && size === "small" && "btn--small", pending && "form-button--pending", className)}
    >
      {pending ? <span className="form-spinner" aria-hidden="true" /> : null}
      {children}
    </button>
  );
});
