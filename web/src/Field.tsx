type FieldProps = {
  name: string;
  value: string;
  unit: string;
  change: (v: string) => void;
  hint?: string;
};
export function Field({ name, value, unit, change, hint }: FieldProps) {
  return (
    <label className="field">
      {name}
      <input
        aria-label={name}
        inputMode="decimal"
        placeholder={hint}
        value={value}
        onChange={(e) => change(e.target.value.trim())}
      />
      <small>{unit}</small>
    </label>
  );
}
