import { feeds, type Feed, type Leg } from './strategies';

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

export function Prices({
  name,
  value,
  update,
  swap,
  full,
  chasing = false,
  quote,
}: {
  name: string;
  value: Leg;
  update: (value: Leg) => void;
  swap: boolean;
  full: boolean;
  chasing?: boolean;
  quote: string;
}) {
  return (
    <div className="leg">
      <div className="row">
        <strong>{name}</strong>
        {swap ? (
          <select
            aria-label={name + '参考价'}
            value={value.feed}
            onChange={(e) => update({ ...value, feed: e.target.value as Feed })}
          >
            {Object.entries(feeds).map(([key, label]) => (
              <option key={key} value={key}>
                {label}
              </option>
            ))}
          </select>
        ) : (
          <small>最新价</small>
        )}
        {!full && (
          <label className="check">
            <input
              type="checkbox"
              checked={value.market}
              onChange={(e) => update({ ...value, market: e.target.checked })}
            />
            {name}后市价
          </label>
        )}
      </div>
      <Field
        name={name + '价'}
        unit={quote}
        value={value.trigger}
        change={(trigger) => update({ ...value, trigger })}
      />
      {!value.market && !full && !chasing && (
        <Field
          name={name + '委托价'}
          unit={quote}
          value={value.px}
          change={(px) => update({ ...value, px })}
        />
      )}
    </div>
  );
}
