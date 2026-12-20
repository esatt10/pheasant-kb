import { forwardRef, type InputHTMLAttributes, type ReactNode } from "react";
import { cx } from "./cx";
import { useFieldControl } from "./fieldContext";

export interface CheckboxProps extends Omit<InputHTMLAttributes<HTMLInputElement>, "type"> {
  label?: ReactNode;
}

export const Checkbox = forwardRef<HTMLInputElement, CheckboxProps>(function Checkbox({ label, className, ...rest }, ref) {
  const { labelId: _labelId, ...control } = useFieldControl(rest, label !== undefined);
  const input = <input {...rest} {...control} ref={ref} type="checkbox" className={cx("form-check__box", label === undefined && className)} />;
  if (label === undefined) return input;
  return (
    <label className={cx("form-check", "form-control", rest.disabled && "form-check--disabled", className)} htmlFor={control.id}>
      {input}
      <span className="form-check__text">{label}</span>
    </label>
  );
});
