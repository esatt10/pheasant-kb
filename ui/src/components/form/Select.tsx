import { forwardRef, type SelectHTMLAttributes } from "react";
import { cx } from "./cx";
import { useFieldControl } from "./fieldContext";

export interface SelectProps extends SelectHTMLAttributes<HTMLSelectElement> {
  compact?: boolean;
}

export const Select = forwardRef<HTMLSelectElement, SelectProps>(function Select({ compact, className, children, ...rest }, ref) {
  const { labelId: _labelId, ...control } = useFieldControl(rest);
  return (
    <select {...rest} {...control} ref={ref} className={cx("text-input", "form-control", compact && "text-input--small", className)}>
      {children}
    </select>
  );
});
