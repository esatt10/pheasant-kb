import { forwardRef, type ChangeEvent, type InputHTMLAttributes } from "react";
import { cx } from "./cx";
import { useFieldControl } from "./fieldContext";

export interface NumberInputProps extends Omit<InputHTMLAttributes<HTMLInputElement>, "type"> {
  compact?: boolean;
  plain?: boolean;
  onValueChange?: (value: number | null) => void;
}

export const NumberInput = forwardRef<HTMLInputElement, NumberInputProps>(function NumberInput({ compact, plain, className, onChange, onValueChange, ...rest }, ref) {
  const { labelId: _labelId, ...control } = useFieldControl(rest);
  const handle = (event: ChangeEvent<HTMLInputElement>) => {
    onChange?.(event);
    if (onValueChange) {
      const raw = event.target.value;
      const parsed = raw === "" ? null : Number(raw);
      onValueChange(parsed === null || Number.isNaN(parsed) ? null : parsed);
    }
  };
  return <input inputMode="decimal" {...rest} {...control} ref={ref} type="number" onChange={handle} className={cx(!plain && "text-input", "form-control", !plain && compact && "text-input--small", className)} />;
});
