import { aligned, positive, scaled } from './orders';

// The form takes a magnitude. The order direction determines the sign.
export function toChange(value: string, decrease: boolean) {
  if (!aligned(value, '0.01') || (decrease && +value >= 100)) return '';
  const wire = scaled(value, -2);
  if (!/^\d{1,16}(?:\.\d{1,4})?$/.test(wire)) return '';
  return (decrease ? '-' : '') + wire;
}

export function magnitude(value: string) {
  const abs = value.replace(/^-/, '');
  return positive(abs) ? scaled(abs, 2) : '';
}

export function signedPercent(value: string) {
  return (value.startsWith('-') ? '−' : '+') + magnitude(value) + '%';
}
