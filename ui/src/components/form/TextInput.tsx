import { forwardRef, type InputHTMLAttributes } from "react";
import { cx } from "./cx";
import { useFieldControl } from "./fieldContext";

export interface TextInputProps extends InputHTMLAttributes<HTMLInputElement> {
  compact?: boolean;
  plain?: boolean;
}

export const TextInput = forwardRef<HTMLInputElement, TextInputProps>(function TextInput({ compact, plain, className, type = "text", ...rest }, ref) {
  const a11y = useFieldControl(rest);
  const { labelId: _labelId, ...control } = a11y;
  return <input {...rest} {...control} ref={ref} type={type} className={cx(!plain && "text-input", "form-control", !plain && compact && "text-input--small", className)} />;
});
