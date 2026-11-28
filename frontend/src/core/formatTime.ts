/**
 * Compact relative time formatter matching reference aesthetics (e.g. "刚刚", "18m", "4h", "10h", "3d").
 * Normalizes naive UTC ISO strings from SQLite (missing timezone suffix) as UTC so local offsets never skew output.
 */
function parseTimestampMs(input: string | number | Date): number {
  if (typeof input === 'number') return input;
  if (input instanceof Date) return input.getTime();
  const trimmed = input.trim();
  const isNaiveIso =
    /^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?$/.test(trimmed);
  const normalized = isNaiveIso ? `${trimmed.replace(' ', 'T')}Z` : trimmed;
  return new Date(normalized).getTime();
}

export function formatRelativeTime(
  input: string | number | Date | null | undefined,
  verbose = false,
): string {
  if (!input) return '';
  const ts = parseTimestampMs(input);
  if (!Number.isFinite(ts)) return '';
  const diffSec = Math.max(0, Math.floor((Date.now() - ts) / 1000));
  if (diffSec < 60) return verbose ? '刚刚' : 'now';
  const diffMin = Math.floor(diffSec / 60);
  if (diffMin < 60) return verbose ? `${diffMin}m ago` : `${diffMin}m`;
  const diffHour = Math.floor(diffMin / 60);
  if (diffHour < 24) return verbose ? `${diffHour}h ago` : `${diffHour}h`;
  const diffDay = Math.floor(diffHour / 24);
  if (diffDay < 30) return verbose ? `${diffDay}d ago` : `${diffDay}d`;
  const date = new Date(ts);
  return `${date.getMonth() + 1}/${date.getDate()}`;
}
