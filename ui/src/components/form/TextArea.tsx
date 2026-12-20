import { forwardRef, type TextareaHTMLAttributes } from "react";
import { cx } from "./cx";
import { useFieldControl } from "./fieldContext";

export interface TextAreaProps extends TextareaHTMLAttributes<HTMLTextAreaElement> {
  compact?: boolean;
}

export const TextArea = forwardRef<HTMLTextAreaElement, TextAreaProps>(function TextArea({ compact, className, rows = 3, ...rest }, ref) {
  const { labelId: _labelId, ...control } = useFieldControl(rest);
  return <textarea {...rest} {...control} ref={ref} rows={rows} className={cx("text-input", "form-control", "form-textarea", compact && "text-input--small", className)} />;
});
