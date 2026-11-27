export type AssetType = 'stock' | 'etf' | 'crypto' | 'fund' | 'index' | 'other';
export type MarketRegion = 'US' | 'EU' | 'ASIA' | 'IL';
export type Currency = 'USD' | 'EUR' | 'GBP' | 'JPY' | 'CHF'
  | 'ILS' | 'HKD' | 'CNY' | 'KRW' | 'TWD' | 'SGD' | 'INR' | 'SEK' | 'DKK' | 'NOK' | 'AUD' | 'CAD' | 'ZAR';

/** Every supported currency, in display order (for currency pickers). */
export const CURRENCIES: Currency[] = [
  'USD', 'EUR', 'GBP', 'JPY', 'CHF',
  'ILS', 'HKD', 'CNY', 'KRW', 'TWD', 'SGD', 'INR', 'SEK', 'DKK', 'NOK', 'AUD', 'CAD', 'ZAR',
];

/** Why the backend (or the dashboard) could not value a holding in the base currency. */
export type UnavailableReason = 'fx_unavailable' | 'lot_currency_check' | 'price_unavailable';

export interface Asset {
  id: string;
  symbol: string;
  name: string;
  exchange?: string;
  currency: Currency;
  assetType: AssetType;
  marketRegion: MarketRegion;
  providerIds?: Record<string, string>;
}

export interface HoldingLot {
  id: string;
  assetId: string;
  quantity: number;
  avgCost: number;
  costCurrency: Currency;
  accountName: string;
  tags?: string[];
  purchaseDate: Date;
  createdAt: Date;
}

export interface CashBalance {
  id: string;
  currency: Currency;
  amount: number;
  accountName: string;
}

export interface WatchlistItem {
  id: string;
  watchlistId: string;
  assetId: string;
  notes?: string;
  targetPrice?: number;
  createdAt: Date;
  currentPrice?: number;
  priceChange?: number;
  priceChangePercent?: number;
  asset?: Asset;
}

export interface Watchlist {
  id: string;
  name: string;
  createdAt: Date;
}

export interface PriceSnapshot {
  id: string;
  assetId: string;
  price: number;
  currency: Currency;
  timestamp: Date;
  source: string;
}

export interface NewsItem {
  id: string;
  assetId?: string;
  title: string;
  summary: string;
  url: string;
  publisher: string;
  publishedAt: Date;
  sentimentScore: number; // -1 to 1
  relevanceScore: number; // 0 to 1
}

export interface PortfolioSnapshot {
  timestamp: Date;
  navBaseCurrency: Currency;
  navValue: number;
  dailyPnL: number;
  dailyPnLPercent: number;
}

export interface FxRate {
  id: string;
  baseCurrency: Currency;
  quoteCurrency: Currency;
  rate: number;
  timestamp: Date;
}

// Computed types for UI
export interface HoldingWithAsset extends HoldingLot {
  asset: Asset;
  currentPrice?: number;
  priceChange?: number;
  priceChangePercent?: number;
  avgCostBase?: number;
  marketValue?: number;
  unrealizedPnL?: number;
  unrealizedPnLPercent?: number;
  weight?: number;
  /** No base-currency value: excluded from every total; value fields are unset. */
  valueUnavailable?: boolean;
  unavailableReason?: UnavailableReason;
}

// Grouped holdings by asset for display
export interface GroupedHolding {
  assetId: string;
  asset: Asset;
  lots: HoldingWithAsset[];
  totalQuantity: number;
  /** Base-currency average cost; null when the group is valueUnavailable. */
  avgCost: number | null;
  currentPrice?: number;
  priceChange?: number;
  priceChangePercent?: number;
  marketValue?: number;
  unrealizedPnL?: number;
  unrealizedPnLPercent?: number;
  weight?: number;
  /** True when any lot is valueUnavailable (first flagged lot's reason). */
  valueUnavailable?: boolean;
  unavailableReason?: UnavailableReason;
}

export interface WatchlistItemWithAsset extends WatchlistItem {
  asset: Asset;
  currentPrice?: number;
  priceChange?: number;
  priceChangePercent?: number;
  change1d?: number;
  change1m?: number;
  change6m?: number;
}

export interface PortfolioSummary {
  totalNav: number;
  baseCurrency: Currency;
  dailyPnL: number;
  dailyPnLPercent: number;
  weeklyPnLPercent?: number;
  monthlyPnLPercent?: number;
  totalCost: number;
  totalUnrealizedPnL: number;
  totalUnrealizedPnLPercent: number;
  lastUpdated: Date;
}

export interface MarketMover {
  asset: Asset;
  price: number;
  change: number;
  changePercent: number;
}

export interface Alert {
  id: string;
  type: 'missing_price' | 'unmapped_symbol' | 'fx_missing' | 'api_error';
  message: string;
  assetId?: string;
  timestamp: Date;
}

// Market indicators (Fear & Greed, VIX, indices, rates, fx, commodities, crypto, breadth)
export type IndicatorCategory =
  | 'sentiment'
  | 'volatility'
  | 'breadth'
  | 'index'
  | 'rates'
  | 'fx'
  | 'commodities'
  | 'crypto';

export type IndicatorRating = 'extreme_fear' | 'fear' | 'neutral' | 'greed' | 'extreme_greed';

export interface MarketIndicator {
  key: string;
  label: string;
  category: IndicatorCategory;
  value: number | null;
  unit: string;
  rating: IndicatorRating | null;
  change: number | null;
  change_pct: number | null;
  source: string;
  error: string | null;
}

export interface IndicatorsResponse {
  as_of: string;
  indicators: MarketIndicator[];
}

// Price alerts / stop-loss (specs: docs/superpowers/specs/2026-07-23-price-alerts-design.md,
// docs/superpowers/specs/2026-08-12-trailing-stop-alerts-design.md)
export type PriceAlertRule = 'price_below' | 'price_above' | 'trailing_stop';
export type PriceAlertIntent = 'buy' | 'sell';
export type PriceAlertStatus = 'active' | 'triggered' | 'unacknowledged';

export interface PriceAlert {
  id: string;
  assetId: string;
  symbol: string;
  name: string;
  /** Currency code of the alert's asset (prices are in this currency). */
  currency: string;
  rule: PriceAlertRule;
  threshold: number | null;
  intent?: PriceAlertIntent | null;
  trailPercent?: number | null;
  trailAmount?: number | null;
  highWaterMark?: number | null;
  currentStopPrice?: number | null;
  note?: string;
  isActive: boolean;
  createdAt: Date;
  triggeredAt?: Date | null;
  triggeredPrice?: number | null;
  acknowledgedAt?: Date | null;
}

export interface CreatePriceAlertPayload {
  assetId?: string;
  symbol?: string;
  rule: PriceAlertRule;
  threshold?: number;
  intent?: PriceAlertIntent;
  trailPercent?: number;
  trailAmount?: number;
  note?: string;
}

export interface UpdatePriceAlertPayload {
  rule?: PriceAlertRule;
  // null explicitly clears a field (undefined leaves it unchanged).
  threshold?: number | null;
  intent?: PriceAlertIntent | null;
  trailPercent?: number | null;
  trailAmount?: number | null;
  note?: string;
  isActive?: boolean;
}

// Portfolio NAV history (dashboard performance chart)
export type PortfolioHistoryPeriod = '1w' | '1m' | '3m' | '6m' | '1y';

export interface PortfolioHistoryPoint {
  date: string;
  nav: number;
  pnl: number;
  pnl_pct: number;
}

export interface PortfolioHistoryResponse {
  base_currency: Currency;
  period: PortfolioHistoryPeriod;
  points: PortfolioHistoryPoint[];
}

// Persisted daily P&L + EOD NAV series
// (spec: docs/superpowers/specs/2026-08-20-daily-pnl-series-design.md)
export interface DailyPnLPoint {
  date: string;
  nav: number;
  dailyPnL: number;
  dailyPnLPercent: number;
  netFlow: number;
}

export interface DailyPnLResponse {
  base_currency: Currency;
  period: PortfolioHistoryPeriod;
  points: DailyPnLPoint[];
}

export interface CompanyListing {
  symbol: string;
  exchange: string | null;
  exchange_name: string | null;
  currency: string | null;
}

export interface Company {
  id: string;
  name: string;
  listings: CompanyListing[];
}
