import { useContext, useRef, type HTMLAttributes, type KeyboardEvent, type ReactNode } from "react";
import { cx } from "./cx";
import { FieldContext } from "./fieldContext";

export interface SegmentedOption<T extends string> {
  value: T;
  label: ReactNode;
  disabled?: boolean;
  title?: string;
}

export interface SegmentedControlProps<T extends string> extends Omit<HTMLAttributes<HTMLDivElement>, "onChange"> {
  value: T;
  onChange: (value: T) => void;
  options: ReadonlyArray<SegmentedOption<T>>;
  disabled?: boolean;
}

export function SegmentedControl<T extends string>({ value, onChange, options, disabled = false, className, ...rest }: SegmentedControlProps<T>) {
  const field = useContext(FieldContext);
  const group = useRef<HTMLDivElement>(null);
  const enabled = options.filter((option) => !option.disabled);
  const selected = options.find((option) => option.value === value);
  const tabStop = selected && !selected.disabled ? selected.value : enabled[0]?.value;
  const move = (event: KeyboardEvent<HTMLButtonElement>, from: number) => {
    const forward = event.key === "ArrowRight" || event.key === "ArrowDown";
    const backward = event.key === "ArrowLeft" || event.key === "ArrowUp";
    const edge = event.key === "Home" || event.key === "End";
    if (!forward && !backward && !edge) return;
    event.preventDefault();
    if (enabled.length === 0) return;
    const at = enabled.findIndex((option) => option.value === options[from].value);
    let next = at;
    if (event.key === "Home") next = 0;
    else if (event.key === "End") next = enabled.length - 1;
    else next = (at + (forward ? 1 : -1) + enabled.length) % enabled.length;
    const target = enabled[next];
    onChange(target.value);
    const buttons = group.current?.querySelectorAll<HTMLButtonElement>('[role="radio"]');
    const index = options.findIndex((option) => option.value === target.value);
    buttons?.[index]?.focus();
  };
  const labelledBy = rest["aria-labelledby"] ?? field?.labelId;
  const describedBy = [rest["aria-describedby"], field?.describedBy].filter(Boolean).join(" ") || undefined;
  return (
    <div
      {...rest}
      ref={group}
      role="radiogroup"
      aria-labelledby={labelledBy}
      aria-describedby={describedBy}
      aria-invalid={rest["aria-invalid"] ?? (field?.invalid ? true : undefined)}
      aria-disabled={disabled || undefined}
      className={cx("form-segmented", className)}
    >
      {options.map((option, index) => {
        const active = option.value === value;
        return (
          <button
            key={option.value}
            type="button"
            role="radio"
            aria-checked={active}
            title={option.title}
            tabIndex={option.value === tabStop ? 0 : -1}
            disabled={disabled || option.disabled}
            className={cx("form-segmented__option", "form-control", active && "form-segmented__option--active")}
            onClick={() => onChange(option.value)}
            onKeyDown={(event) => move(event, index)}
          >
            {option.label}
          </button>
        );
      })}
    </div>
  );
}
