import type { HTMLAttributes } from "react";
import { cx } from "./cx";

export interface FormActionsProps extends HTMLAttributes<HTMLDivElement> {
  align?: "start" | "end" | "between";
}

export function FormActions({ align = "start", className, ...rest }: FormActionsProps) {
  return <div {...rest} className={cx("form-actions", `form-actions--${align}`, className)} />;
}
