// Human-readable byte size for read-time note file metadata (todo 4778).
//
// Mirrors the CLI's `(png · 48 KB · …)` shape: binary units, one decimal below
// 10 and whole numbers above, no trailing `.0`. Invalid input renders empty so
// a missing `size_bytes` never shows `NaN`.
const UNITS = ["B", "KB", "MB", "GB", "TB", "PB"] as const;

export function formatSize(bytes: number | null | undefined): string {
  if (typeof bytes !== "number" || !Number.isFinite(bytes) || bytes < 0) return "";
  if (bytes < 1024) return `${Math.round(bytes)} B`;
  let value = bytes;
  let unit = 0;
  while (value >= 1024 && unit < UNITS.length - 1) {
    value /= 1024;
    unit += 1;
  }
  const rounded = Math.round(value * 10) / 10;
  return `${rounded >= 10 ? Math.round(rounded) : rounded} ${UNITS[unit]}`;
}
