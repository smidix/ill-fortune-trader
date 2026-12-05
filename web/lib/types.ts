export type Side = "buy" | "sell";

export interface Account {
  login: number;
  server: string;
  currency: string;
  leverage: number;
  balance: number;
  equity: number;
  margin: number;
  margin_free: number;
  margin_level: number;
  profit: number;
  credit?: number; // the broker's credit/bonus: part of equity, not your money
  is_demo: boolean;
}

export interface Position {
  ticket: number;
  symbol: string;
  side: Side;
  volume: number;
  price_open: number;
  price_current: number;
  sl: number | null;
  tp: number | null;
  profit: number;
  swap: number;
  time: number;
  comment?: string;
}

export interface RuleStatus {
  day: string;
  login: number;
  start_equity: number;
  equity: number;
  pnl_today: number;
  pnl_today_all?: number; // every account's manual P/L today: what the daily loss limit counts
  other_accounts?: { login: number; pnl_today: number; risk: number; seen_at: number | null }[];
  locked: boolean;
  lock_reason: string | null;
  target_reached: boolean;
  done_for_today: boolean;
  remaining_loss_allowance: number;
  rules: {
    max_lot: number;
    max_lot_by_symbol?: Record<string, number>; // manual cap per symbol (RULE_MAX_LOT_BY_SYMBOL), else max_lot
    max_open_positions: number;
    daily_loss_limit: number;
    profit_target_min: number;
    profit_target_max: number;
    lock_on_profit_target: boolean;
    allow_sl_widening: boolean;
    sl_required: boolean;
  };
}

export interface PendingOrder {
  ticket: number;
  symbol: string;
  side: Side;
  kind: "limit" | "stop";
  volume: number;
  price: number;
  sl: number | null;
  tp: number | null;
  time: number;
  comment?: string;
}

export interface SavedAccount {
  login: number;
  server: string;
  label: string | null;
  has_password: boolean;
  added_at: number;
  /** last known equity (this account now, or from an agent terminal on it) */
  equity?: number | null;
  equity_at?: number | null;
  demo?: boolean | null;
}

export interface Drawing {
  id: string;
  symbol: string;
  name: string;
  points: { timestamp: number; value: number }[];
  styles?: unknown;
  extendData?: unknown;
  updatedAt?: number;
}

export interface TPPlan {
  ticket: number;
  symbol: string;
  side: Side;
  breakeven: boolean;
  levels: { id: number; idx: number; price: number; volume: number; done: boolean }[];
}

export interface Snapshot {
  account: Account;
  positions: Position[];
  orders: PendingOrder[];
  tp_plans?: TPPlan[];
  status: RuleStatus;
  symbols: string[];
  mode: "mock" | "mt5";
  /** price feed health (bridge/app/feed.py) */
  feed?: { ok: boolean; reason: string; age_s: number | null; stale_min: number; connected: boolean };
}

export interface Tick {
  symbol: string;
  bid: number;
  ask: number;
  time_msc: number;
}

export interface Candle {
  time: number;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
}

export interface Trade {
  position_id: number;
  symbol: string;
  side: Side;
  volume: number;
  open_time: number;
  close_time: number;
  open_price: number;
  close_price: number;
  gross_profit: number;
  costs: number;
  net_profit: number;
  closed: boolean;
  /** from the bridge's archive of all accounts (journal filters) */
  login?: number;
  demo?: boolean;
  agent_id?: number | null;
}

export interface JournalEntry {
  position_id: number;
  setup: string;
  emotion: number | null; // 1..5
  rule_breaks: string[];
  notes: string;
  updated_at?: string;
}

export interface RuleEvent {
  id: number;
  ts: number;
  day: string;
  kind: "reject" | "lock" | "target" | "order" | "modify" | "close" | "cancel" | "account" | "info";
  code: string;
  message: string;
  payload: unknown;
}

export interface ApiError {
  error: string;
  message: string;
}

// ---- AI assistant ----
export type AIProviderId = "claude" | "codex";

export interface AIProviderStatus {
  id: AIProviderId;
  label: string;
  installed: boolean;
  logged_in: boolean;
  version: string | null;
  detail: string | null;
  login_help: string;
  models?: { id: string; label: string; description: string }[];
}

export interface AISettings {
  default_provider: AIProviderId;
  models: Record<AIProviderId, string>;
  voice_models: Record<AIProviderId, string>;
  voice_provider?: AIProviderId;
  allow_trading: boolean;
}

export type AIPart =
  | { type: "text"; text: string }
  | { type: "thinking"; text: string }
  | { type: "tool"; id: string | null; name: string; input: Record<string, unknown> | null; ok: boolean | null; output: string | null };

export interface AIMessage {
  role: "user" | "assistant";
  parts: AIPart[];
  error: string | null;
  ts: number;
}

export interface AIConversationMeta {
  id: string;
  title: string;
  provider: AIProviderId;
  model: string | null;
  created_at: number;
  updated_at: number;
  running?: boolean;
}

export interface AIConversation extends AIConversationMeta {
  messages: AIMessage[];
  running: boolean;
  pending: AIPart[] | null;
}

export type AIEvent =
  | { type: "conversation"; id: string; provider: AIProviderId; title: string }
  | { type: "text"; delta: string }
  | { type: "thinking"; delta: string }
  | { type: "tool"; id: string | null; name: string; input: Record<string, unknown> | null }
  | { type: "tool_result"; id: string | null; ok: boolean; output: string }
  | { type: "error"; message: string }
  | { type: "done" }
  | { type: "ping" };

// ---- strategies & agents ----
export type TemplateId = "ema_cross" | "rsi_reversion" | "breakout" | "asia_sweep" | "custom" | "ai";

export interface TemplateParam {
  key: string;
  label: string;
  default: number;
  min: number;
  max: number;
  step: number;
}

export interface StrategyTemplate {
  label: string;
  description: string;
  params: TemplateParam[];
  syntax?: string;
}

export interface StrategyConfig {
  name: string;
  template: TemplateId;
  symbol: string;
  timeframe: string;
  params: Record<string, number>;
  risk: { atr_period: number; sl_atr: number; tp_atr: number; sizing: "fixed" | "risk"; lot: number; risk_usd: number;
    sl_mode?: "atr" | "swing"; swing_bars?: number; sl_buffer_atr?: number; tp_r?: number; min_rr?: number; min_sl_atr?: number; no_limit?: boolean };
  filters: { hours_from: number; hours_to: number; weekdays: number[]; close_on_opposite: boolean; max_positions?: number;
    close_hour?: number; cooldown_bars?: number; news?: NewsFilter };
  ai_filter: { enabled: boolean; provider: AIProviderId; instructions: string };
  rules?: { long: string; short: string; exit_long: string; exit_short: string };
  ai_strategy?: AIStrategy;
}

export interface KnowledgeSection { title: string; text: string }
export interface AIStrategy {
  provider: AIProviderId;
  instructions: string;
  /** the AI's handbook: setups, rules, when to stay out - sent with every decision */
  knowledge?: KnowledgeSection[];
  /** every_bar = ask on each closed bar; events = only on structure breaks, FVGs, EMA 50, open position (+ every 4 h) */
  trigger?: "every_bar" | "events";
  /** review each closed trade and use the lessons in later decisions */
  learn?: boolean;
  lessons_in_prompt?: number;
  /** a fast model screens bars without a position first; only what it passes goes to the main model */
  screen?: boolean;
}

export interface AILesson {
  id: number; strategy_id: number; ts: number; source: "live" | "test"; run_id: number | null; active: boolean;
  result_r: number | null; verdict: string | null; tags: string[]; lesson: string;
}

export interface AITestStats {
  count: number; wins: number; win_rate: number; net: number; profit_factor: number | null; expectancy_r: number | null;
  max_drawdown: number; avg_win: number; avg_loss: number; avg_hold_min?: number | null; start_balance?: number; end_balance?: number;
}
export interface AITestTrade {
  side: Side; volume: number; entry: number; sl0: number; sl: number; tp: number | null; time: number; exit: number;
  exit_time: number; pnl: number; r: number; risk: number; exit_reason: string; phase: "train" | "test";
  reason: string; analysis: string; reasons: string[]; mfe_r: number; mae_r: number; lesson?: string;
  plan?: { ogiltig_om?: string; "mål"?: string; hantering?: string } | null; balance?: number | null; entry_type?: string;
}
export interface AITestProgress {
  done: number; total: number; phase: "train" | "test"; calls: { train: number; test: number }; budget: { train: number | null; test: number | null };
  trades: { train: number; test: number }; net: { train: number; test: number }; lessons: number; last: string;
  wins?: { train: number; test: number }; r?: { train: number; test: number }; bar_time?: number;
  open?: { side: Side; phase: "train" | "test" } | null; paused?: boolean; feed?: AITestFeed[];
  card?: AITestCard;
}
export type Verdict = "fortsätt" | "justera" | "släng" | "för lite data";
/** the numbers the Labb lists and compares tests by */
export interface AITestCard {
  kind: "blind" | "backtest"; template: TemplateId; symbol: string; timeframe: string;
  train: Partial<AITestStats> | null; test: Partial<AITestStats> | null; per_week: number | null;
  period: { from: number; to: number; split: number | null } | null; verdict?: Verdict | null; headline?: string | null;
}
export interface AITestSummary {
  verdict?: Verdict; headline?: string; summary?: string; few_trades_because?: string | null; suggestions?: string[];
  revised_instructions?: string | null; changes?: Record<string, number>; pending?: boolean; error?: string;
}
export interface AITestFeed { t: number; kind: "ai" | "trade" | "lesson" | "info"; action: string | null; text: string; phase?: "train" | "test"; r?: number }
export interface AITestResult {
  status: string; error?: string;
  period: { from: number; to: number; split: number | null };
  train: AITestStats; test: AITestStats; calls: { train: number; test: number }; budget: { train: number | null; test: number | null };
  decisions: Record<string, number>; trades: AITestTrade[]; lessons: { lesson: string; tags: string[]; verdict: string | null; result_r: number }[];
  principles: string[]; blind: boolean; warnings: string[]; feed?: AITestFeed[];
  kind?: "blind" | "backtest"; summary?: AITestSummary; missed?: { found: number; reviewed: number };
}
export interface AITestRun {
  id: number; strategy_id: number | null; created_at: number; status: "running" | "done" | "error" | "cancelled";
  params: { date_from: string; date_to: string | null; train_share: number; max_calls: number | null; blind: boolean; learn: boolean; model: string | null; provider: string | null; kind?: "backtest"; capital?: number | null };
  progress: AITestProgress | null; result?: AITestResult | null; strategy_name?: string;
}

export interface NewsFilter { enabled: boolean; before: number; after: number; impact: "high" | "medium" }

export interface NewsEvent { ts: number; currency: string; impact: "high" | "medium" | "low" | "holiday"; title: string; forecast: string | null; previous: string | null }

export interface Strategy {
  id: number;
  name: string;
  config: StrategyConfig;
  created_at: number;
  updated_at: number;
}

export interface AgentConfig {
  limits: { max_lot: number | null; max_positions: number | null; max_daily_loss: number | null; max_total_loss: number | null; capital?: number | null };
  ai: { provider: AIProviderId; model: string };
  /** the agent's avatar: an emoji (or its first letter) on a colour */
  look?: { emoji: string | null; color: string | null };
}

export interface Agent {
  id: number;
  name: string;
  /** the account's agent terminal on the server (null = not hosted by the bridge, e.g. the mock broker) */
  host?: { status: "starting" | "running" | "error"; message: string; since: number } | null;
  config: Partial<AgentConfig>;
  strategy_id: number;
  strategy_name: string;
  strategy: StrategyConfig | null;
  login: number;
  enabled: boolean;
  running: boolean;
  runner_role: "main" | "agent" | null;
  heartbeat: number | null;
  last_error: string | null;
  /** close time (UTC s) of the last bar the agent handled */
  last_bar?: number | null;
  last_event?: AgentEvent | null;
  timeframe_s?: number | null;
  /** time (UTC s) of the symbol's latest price; old = market closed, not a stalled agent */
  last_tick?: number | null;
  /** inside its trading hours now? (outside: the card says "Vilar · handlar 14–22") */
  session?: { open: boolean; next_open: number | null; hours: string | null; weekdays: number[] } | null;
  snapshot: {
    equity: number;
    balance: number;
    is_demo: boolean;
    positions: ({ ticket: number; symbol: string; side: Side; volume: number; price_open: number; sl: number; tp: number | null; profit: number; time: number } & AgentWhy)[];
    trades?: (Trade & AgentWhy)[];
    /** closed result today / last 30 days over all trades (`trades` holds only the latest) */
    stats?: { today: number; net_30d: number; count_30d: number; wins_30d: number };
  } | null;
}

export interface AgentWhy {
  signal: { reason: string; indicators: Record<string, number>; bar: number } | null;
  ai: { approve: boolean; reason: string; analysis: string } | null;
}

export interface AgentEvent {
  id: number;
  agent_id: number;
  ts: number;
  kind: "signal" | "skip" | "ai" | "order" | "close" | "error" | "info";
  message: string;
  payload: { analysis?: string; approve?: boolean; reason?: string } | null;
}

export interface BacktestTrade {
  side: Side;
  volume: number;
  entry: number;
  exit: number;
  sl: number;
  tp: number | null;
  time: number;
  exit_time: number;
  pnl: number;
  reason: string;
  exit_reason: string;
  risk: number;
}

export interface BacktestResult {
  from: number | null;
  to: number | null;
  bars: number;
  trades: BacktestTrade[];
  equity: [number, number][];
  stats: {
    count: number;
    wins: number;
    win_rate: number;
    net: number;
    gross_profit: number;
    gross_loss: number;
    profit_factor: number | null;
    avg_win: number;
    avg_loss: number;
    max_drawdown: number;
    return_pct: number;
    expectancy_r?: number | null;
    skipped: { session: number; daily_limit: number; size: number; news?: number; cooldown?: number };
  };
  split?: { at: number | null; oos_share: number; in_sample: BacktestStats; out_of_sample: BacktestStats };
  spread?: { mult: number; avg: number; from_bars: boolean };
  data?: { first: number; last: number; count: number; requested_from?: number };
  warnings?: string[];
}

export interface BacktestStats { count: number; win_rate: number; net: number; profit_factor: number | null; expectancy_r: number | null; max_drawdown: number }
