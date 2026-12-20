import { forwardRef, type ButtonHTMLAttributes, type ReactNode } from "react";
import { cx } from "./cx";
import { useFieldControl } from "./fieldContext";

export interface SwitchProps extends Omit<ButtonHTMLAttributes<HTMLButtonElement>, "onChange" | "role" | "value"> {
  checked: boolean;
  onCheckedChange: (checked: boolean) => void;
  label?: ReactNode;
}

export const Switch = forwardRef<HTMLButtonElement, SwitchProps>(function Switch({ checked, onCheckedChange, label, className, onClick, disabled, ...rest }, ref) {
  const { labelId, required: _required, ...control } = useFieldControl(rest, label !== undefined);
  const labelling = label === undefined && labelId && !rest["aria-label"] && !rest["aria-labelledby"] ? { "aria-labelledby": labelId } : {};
  const button = (
    <button
      {...rest}
      {...control}
      {...labelling}
      ref={ref}
      type="button"
      role="switch"
      aria-checked={checked}
      disabled={disabled}
      className={cx("form-switch", "form-control", checked && "form-switch--on", label === undefined && className)}
      onClick={(event) => {
        onClick?.(event);
        if (!event.defaultPrevented) onCheckedChange(!checked);
      }}
    >
      <span className="form-switch__thumb" aria-hidden="true" />
    </button>
  );
  if (label === undefined) return button;
  return (
    <span className={cx("form-check", disabled && "form-check--disabled", className)}>
      {button}
      <label className="form-check__text" htmlFor={control.id}>
        {label}
      </label>
    </span>
  );
});
