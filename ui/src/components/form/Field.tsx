import { useId, type HTMLAttributes, type ReactNode } from "react";
import { FieldContext } from "./fieldContext";

export interface FieldProps extends Omit<HTMLAttributes<HTMLDivElement>, "children"> {
  label: ReactNode;
  hint?: ReactNode;
  error?: ReactNode;
  required?: boolean;
  hideLabel?: boolean;
  group?: boolean;
  children: ReactNode;
}

export function Field({ label, hint, error, required = false, hideLabel = false, group = false, children, className, ...rest }: FieldProps) {
  const base = useId();
  const id = `${base}-control`;
  const labelId = `${base}-label`;
  const hintId = `${base}-hint`;
  const errorId = `${base}-error`;
  const hasError = error !== undefined && error !== null && error !== false && error !== "";
  const hasHint = hint !== undefined && hint !== null && hint !== false && hint !== "";
  const describedBy = [hasHint ? hintId : null, hasError ? errorId : null].filter(Boolean).join(" ") || undefined;
  const labelClass = hideLabel ? "form-field__label visually-hidden" : "form-field__label";
  const marker = required ? (
    <span className="form-field__required" aria-hidden="true">
      {" *"}
    </span>
  ) : null;
  return (
    <FieldContext.Provider value={{ id, labelId, describedBy, invalid: hasError, required }}>
      <div className={["form-field", className].filter(Boolean).join(" ")} {...rest}>
        {group ? (
          <span id={labelId} className={labelClass}>
            {label}
            {marker}
          </span>
        ) : (
          <label id={labelId} htmlFor={id} className={labelClass}>
            {label}
            {marker}
          </label>
        )}
        {children}
        {hasHint ? (
          <p id={hintId} className="form-field__hint">
            {hint}
          </p>
        ) : null}
        {hasError ? (
          <p id={errorId} className="form-field__error" role="alert">
            {error}
          </p>
        ) : null}
      </div>
    </FieldContext.Provider>
  );
}
