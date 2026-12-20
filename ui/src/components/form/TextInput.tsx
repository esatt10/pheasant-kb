import { forwardRef, type InputHTMLAttributes } from "react";
import { cx } from "./cx";
import { useFieldControl } from "./fieldContext";

export interface TextInputProps extends InputHTMLAttributes<HTMLInputElement> {
  compact?: boolean;
}

export const TextInput = forwardRef<HTMLInputElement, TextInputProps>(function TextInput({ compact, className, type = "text", ...rest }, ref) {
  const a11y = useFieldControl(rest);
  const { labelId: _labelId, ...control } = a11y;
  return <input {...rest} {...control} ref={ref} type={type} className={cx("text-input", "form-control", compact && "text-input--small", className)} />;
});
