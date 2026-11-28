/**
 * Compact relative time formatter matching reference aesthetics (e.g. "刚刚", "18m", "4h", "10h", "3d").
 */
export function formatRelativeTime(input: string | number | Date | null | undefined, verbose = false): string {
  if (!input) return '';
  const ts = typeof input === 'number' ? input : new Date(input).getTime();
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
