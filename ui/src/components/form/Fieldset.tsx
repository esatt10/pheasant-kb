import type { FieldsetHTMLAttributes, ReactNode } from "react";
import { cx } from "./cx";

export interface FieldsetProps extends FieldsetHTMLAttributes<HTMLFieldSetElement> {
  legend: ReactNode;
  hideLegend?: boolean;
}

export function Fieldset({ legend, hideLegend = false, className, children, ...rest }: FieldsetProps) {
  return (
    <fieldset {...rest} className={cx("form-fieldset", className)}>
      <legend className={cx("form-fieldset__legend", hideLegend && "visually-hidden")}>{legend}</legend>
      {children}
    </fieldset>
  );
}
