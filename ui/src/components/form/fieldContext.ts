import { createContext, useContext, useId } from "react";

export interface FieldContextValue {
  id: string;
  labelId: string;
  describedBy: string | undefined;
  invalid: boolean;
  required: boolean;
}

export const FieldContext = createContext<FieldContextValue | null>(null);

export interface ControlA11yProps {
  id?: string;
  required?: boolean;
  "aria-describedby"?: string;
  "aria-invalid"?: boolean | "true" | "false" | "grammar" | "spelling";
}

export interface ControlA11y {
  id: string;
  required: boolean | undefined;
  "aria-describedby": string | undefined;
  "aria-invalid": ControlA11yProps["aria-invalid"];
  labelId: string | undefined;
}

export function useFieldControl(props: ControlA11yProps, ownLabel = false): ControlA11y {
  const field = useContext(FieldContext);
  const generated = useId();
  const inField = field !== null && !ownLabel;
  const id = props.id ?? (inField ? field.id : generated);
  const describedBy = [props["aria-describedby"], field?.describedBy].filter(Boolean).join(" ") || undefined;
  const invalid = props["aria-invalid"] ?? (field?.invalid ? true : undefined);
  return {
    id,
    required: props.required ?? (field?.required ? true : undefined),
    "aria-describedby": describedBy,
    "aria-invalid": invalid,
    labelId: inField ? field.labelId : undefined,
  };
}
