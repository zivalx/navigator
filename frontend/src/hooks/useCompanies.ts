import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { api } from '@/lib/api';
import type { Company } from '@/lib/types';
import { usePortfolio } from '@/contexts/PortfolioContext';

// Linking runs in the background after a holding is added (up to ~10 s on the
// backend), so look again shortly after and once more after that budget.
const RELOAD_DELAYS_MS = [4000, 11000];

/**
 * Companies listed on two or more exchanges, keyed by listing symbol.
 * Loads on mount and whenever the set of held symbols changes (plus one
 * delayed re-fetch, because the backend links after the add returns).
 */
export function useCompanies() {
  const { groupedHoldings } = usePortfolio();
  const [companies, setCompanies] = useState<Company[]>([]);
  const firstRun = useRef(true);

  const heldKey = useMemo(
    () => groupedHoldings.map(g => g.asset.symbol).sort().join(','),
    [groupedHoldings],
  );

  const refresh = useCallback(async () => {
    try {
      setCompanies(await api.getCompanies());
    } catch {
      // Tags are a nicety: keep what we have if the call fails.
    }
  }, []);

  useEffect(() => {
    void refresh();
    if (firstRun.current) {
      firstRun.current = false;
      return;
    }
    const timers = RELOAD_DELAYS_MS.map(ms => setTimeout(() => void refresh(), ms));
    return () => timers.forEach(clearTimeout);
  }, [heldKey, refresh]);

  const bySymbol = useMemo(() => {
    const map = new Map<string, Company>();
    for (const company of companies) {
      for (const listing of company.listings) map.set(listing.symbol, company);
    }
    return map;
  }, [companies]);

  return { bySymbol, refresh };
}
