import type { AgentCacheStatus } from '@/lib/agent/client';

const GIB = 1024 ** 3;
/** Fallbacks only when the backend reply omitted a usable number. */
const FALLBACK_QUOTA_BYTES = 3 * GIB;
const FALLBACK_WARN_BYTES = 2.5 * GIB;

export function formatGibibytes(bytes: number | null | undefined): string {
  if (typeof bytes !== 'number' || !Number.isFinite(bytes) || bytes < 0) return '0.0';
  return (bytes / GIB).toFixed(1);
}

function usable(value: number | undefined, fallback: number, allowZero: boolean): number {
  if (typeof value !== 'number' || !Number.isFinite(value) || value < 0) return fallback;
  if (value === 0 && !allowZero) return fallback;
  return value;
}

/**
 * Display strings for the cache warning banner.
 *
 * Thresholds and quota always come from the backend status; the constants are a
 * last-resort fallback, never a second opinion about the server's numbers.
 */
export function describeAgentCache(
  status: Pick<AgentCacheStatus, 'used_bytes' | 'quota_bytes' | 'warn_bytes'> | null | undefined,
): { used: string; quota: string; warn: string } {
  const used = usable(status?.used_bytes, 0, true);
  const quota = usable(status?.quota_bytes, FALLBACK_QUOTA_BYTES, false);
  const warn = usable(status?.warn_bytes, FALLBACK_WARN_BYTES, false);
  return {
    used: formatGibibytes(used),
    quota: formatGibibytes(quota),
    warn: formatGibibytes(warn),
  };
}
