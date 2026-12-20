import { forwardRef, type TextareaHTMLAttributes } from "react";
import { cx } from "./cx";
import { useFieldControl } from "./fieldContext";

export interface TextAreaProps extends TextareaHTMLAttributes<HTMLTextAreaElement> {
  compact?: boolean;
  plain?: boolean;
}

export const TextArea = forwardRef<HTMLTextAreaElement, TextAreaProps>(function TextArea({ compact, plain, className, rows = 3, ...rest }, ref) {
  const { labelId: _labelId, ...control } = useFieldControl(rest);
  return <textarea {...rest} {...control} ref={ref} rows={rows} className={cx(!plain && "text-input", "form-control", !plain && "form-textarea", !plain && compact && "text-input--small", className)} />;
});
