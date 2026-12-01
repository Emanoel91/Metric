"""
metric_common.py — shared Metric API client + parsing helpers.

Used by:
  - Metric_Dashboard.py          (the Streamlit dashboard)
  - collect_daily_snapshot.py    (records one snapshot per UTC day for the Over-Time charts)

Docs: https://docs.metric.xyz/reference/api   (Base URL: https://api.metric.xyz)
"""
import os
import time

import numpy as np
import pandas as pd
import requests

BASE_URL = os.environ.get("METRIC_API_URL", "https://api.metric.xyz").rstrip("/")
API_KEY = os.environ.get("METRIC_API_KEY", "").strip()   # optional: a valid key only raises rate limits

DEFAULT_CHAINS = {1: "Ethereum", 56: "BSC"}               # fallback if /chains cannot be parsed
WINDOWS = ("24h", "7d", "30d", "all")
HORIZONS = ("1m", "5m", "30m")
Q64 = float(2 ** 64)
SENTINEL_ASK = 2 ** 128 - 1
DEPTH_BANDS = [0.001, 0.0025, 0.005, 0.01, 0.02, 0.05]   # ±0.1% … ±5%
BATCH_SIZE = 100
EXPLORERS = {1: "https://etherscan.io/address/", 56: "https://bscscan.com/address/"}


class MetricAPIError(Exception):
    pass


# ─────────────────────────────── HTTP ────────────────────────────────
def api(method, path, params=None, body=None, retries=4, timeout=45):
    """Call the Metric API with retry/backoff on 429 and 5xx. Returns parsed JSON."""
    headers = {"Accept": "application/json", "User-Agent": "metric-dashboard/1.0"}
    if API_KEY:  # never send a placeholder key: an invalid key returns 401 even on public endpoints
        headers["Authorization"] = f"Bearer {API_KEY}"
    last = None
    for attempt in range(retries):
        try:
            r = requests.request(method, f"{BASE_URL}{path}", params=params, json=body,
                                 headers=headers, timeout=timeout)
        except requests.RequestException as e:
            last = e
            time.sleep(1.5 * (attempt + 1))
            continue
        if r.status_code == 429:
            try:
                wait = float(r.headers.get("Retry-After", 2))
            except ValueError:
                wait = 2.0
            last = MetricAPIError("429 rate limited")
            time.sleep(min(wait, 30))
            continue
        if r.status_code in (500, 502, 503):
            last = MetricAPIError(f"{r.status_code} {r.text[:200]}")
            time.sleep(1.5 * (attempt + 1))
            continue
        if r.status_code >= 400:
            raise MetricAPIError(f"{r.status_code} {r.text[:400]}")
        return r.json()
    raise MetricAPIError(f"Request failed ({path}): {last}")


def parse_chains(payload):
    """Parse GET /public/v1/chains defensively (list of objects / ids, or a mapping)."""
    items = payload
    if isinstance(payload, dict):
        items = next((payload[k] for k in ("data", "chains", "result") if isinstance(payload.get(k), list)), None)
        if items is None:
            items = []
            for k, v in payload.items():
                if str(k).isdigit():
                    items.append({"chainId": int(k), "name": str(v)})
                elif str(v).isdigit():
                    items.append({"chainId": int(v), "name": str(k)})
    out = {}
    for it in items or []:
        if isinstance(it, int):
            out[it] = DEFAULT_CHAINS.get(it, f"Chain {it}")
        elif isinstance(it, dict):
            cid = next((it[k] for k in ("chainId", "chain_id", "id") if it.get(k) is not None), None)
            name = next((it[k] for k in ("name", "chain", "chainName", "displayName") if it.get(k)), None)
            if cid is not None and str(cid).isdigit():
                cid = int(cid)
                out[cid] = str(name) if name else DEFAULT_CHAINS.get(cid, f"Chain {cid}")
    return out or dict(DEFAULT_CHAINS)


def fetch_chains():
    try:
        return parse_chains(api("GET", "/public/v1/chains"))
    except MetricAPIError:
        return dict(DEFAULT_CHAINS)


def fetch_pool_rows(chain_id, include24h=True, min_tvl=0, blacklisted=False, max_pages=60):
    """Every pool on a chain (paginated with nextOffset). min_tvl=0 disables the API's default $10 floor."""
    rows, offset = [], 0
    for _ in range(max_pages):
        params = {"count": 500, "offset": offset, "sortBy": "tvl", "sortOrder": "desc"}
        if include24h:
            params["include24h"] = "true"
        if blacklisted:
            params["blacklistedOnly"] = "true"
        else:
            params["minTvlFiat"] = min_tvl
        resp = api("GET", f"/public/v1/evm/{chain_id}/metadata", params)
        rows += resp.get("data") or []
        nxt = resp.get("nextOffset")
        if nxt is None:
            break
        offset = nxt
    return rows


# ─────────────────────────────── Parsing ─────────────────────────────
def _n(x):
    try:
        return np.nan if x is None else float(x)
    except (TypeError, ValueError):
        return np.nan


def _g(d, *keys):
    for k in keys:
        if not isinstance(d, dict):
            return None
        d = d.get(k)
    return d


def _short(a):
    return f"{a[:6]}…{a[-4:]}" if isinstance(a, str) and len(a) > 12 else (a or "")


def parse_pool(r, chain_id, chain_name):
    """Flatten one /metadata pool object into a single flat dict (nothing is dropped)."""
    pd_ = r.get("priceProviderDetails") or {}
    a = r.get("analytics24h") or {}
    vb = r.get("volumeByWindow") or {}
    mk = r.get("markoutByWindow") or {}
    ext = r.get("extensionDetails") or {}
    sl, pv = ext.get("stopLoss") or {}, ext.get("priceVelocity") or {}
    cls = r.get("classificationSummary") or {}
    reasons = cls.get("reasonCodes") or []
    cooldown = r.get("priceProviderCooldownSecs")
    cd = _n(cooldown)

    rec = {
        "chain_id": chain_id, "chain": chain_name, "pool": r.get("poolAddress"), "pair": r.get("pair"),
        "contract_version": r.get("contractVersion"),
        "created_block": _n(r.get("createdBlockNumber")), "created_ts": _n(r.get("createdTimestamp")),
        "token0": r.get("token0"), "token1": r.get("token1"),
        "sym0": r.get("token0Symbol"), "sym1": r.get("token1Symbol"),
        "name0": r.get("token0Name"), "name1": r.get("token1Name"),
        "dec0": _n(r.get("token0Decimals")), "dec1": _n(r.get("token1Decimals")),
        "logo0": r.get("token0LogoUrl"), "logo1": r.get("token1LogoUrl"),
        "color0": r.get("token0BrandColor"), "color1": r.get("token1BrandColor"),
        "price0": _n(r.get("token0FiatPrice")), "price1": _n(r.get("token1FiatPrice")),
        "tvl": _n(r.get("tvlFiat", a.get("tvlFiat"))),
        # price provider
        "provider": r.get("priceProviderAddress"), "provider_type": pd_.get("providerType"),
        "provider_status": r.get("priceProviderStatus"), "provider_since_block": _n(r.get("priceProviderSinceBlock")),
        "cooldown_secs": np.nan if (cd != cd or cd >= 2 ** 53) else cd,
        "cooldown_never": bool(cd == cd and cd >= 2 ** 53),
        "locked_pricing": bool(r.get("lockedPricing")),
        "pending_provider_change": r.get("priceProviderChange") is not None,
        "p_oracle": pd_.get("oracle"), "p_feed_mode": pd_.get("feedMode"), "p_source": pd_.get("source"),
        "p_margin_step": pd_.get("marginStep"), "p_min_margin": pd_.get("minMargin"),
        "p_max_ref_staleness": _n(pd_.get("maxRefStaleness")), "p_max_spread_mult": pd_.get("maxSpreadMult"),
        "p_mutable_params": pd_.get("mutableParams"), "p_confidence": pd_.get("confidenceParam"),
        "p_base_max_staleness": _n(pd_.get("baseMaxStaleness")), "p_quote_max_staleness": _n(pd_.get("quoteMaxStaleness")),
        "p_base_spread_mult": pd_.get("baseSpreadMult"), "p_quote_spread_mult": pd_.get("quoteSpreadMult"),
        "p_max_time_delta": _n(pd_.get("maxTimeDelta")),
        # curator & fees
        "creator": r.get("creator"), "admin": r.get("admin"), "admin_username": r.get("adminUsername"),
        "verified_admin": bool(r.get("verifiedAdmin")), "fee_destination": r.get("adminFeeDestination"),
        "spread_protocol_fee_e6": _n(r.get("spreadProtocolFeeE6")), "spread_admin_fee_e6": _n(r.get("spreadAdminFeeE6")),
        "notional_protocol_fee_e8": _n(r.get("protocolNotionalFeeE8")), "notional_admin_fee_e8": _n(r.get("adminNotionalFeeE8")),
        # returns
        "apr_7d_bps": _n(r.get("aprBps7d")), "trading_pnl_apr_7d_bps": _n(r.get("tradingPnlAprBps7d")),
        "vol_7d": _n(vb.get("7d")), "vol_30d": _n(vb.get("30d")), "vol_all": _n(vb.get("all")),
        # state & access
        "pause_level": _n(r.get("pauseLevel")), "cur_bin": _n(r.get("curBinIdx")),
        "deposit_allowlist": bool(r.get("depositWhitelistingEnabled")),
        "deposit_allowlist_provider": r.get("depositAllowlistProvider"),
        # extensions
        "extensions": ", ".join(r.get("extensions") or []), "ext_count": len(r.get("extensions") or []),
        "has_stop_loss": bool(sl), "has_price_velocity": bool(pv),
        "sl_drawdown_pct": _n(sl.get("drawdownE6")) / 1e6 * 100, "sl_timelock_secs": _n(sl.get("timelockSecs")),
        "sl_decay_pct_day": _n(sl.get("decayPerSecondE18")) / 1e18 * 86400 * 100,
        "sl_phases": ", ".join(sl.get("phases") or []),
        "pv_max_change_pct_block": _n(pv.get("maxChangePerBlockE18")) / 1e18 * 100,
        "pv_phases": ", ".join(pv.get("phases") or []),
        # classification
        "tier": cls.get("tierQualification") or "unclassified", "reason_codes": ", ".join(reasons),
        "reason_list": list(reasons),
        # contracts
        "pool_factory": r.get("poolFactoryAddress"), "pool_deployer": r.get("poolDeployerAddress"),
        "liquidity_adder": r.get("liquidityAdderAddress"), "data_provider": r.get("dataProviderAddress"),
        "deposit_allowlist_addr": r.get("depositAllowlistAddress"), "quoter": r.get("quoterAddress"),
        "oracle_stop_loss_addr": r.get("oracleValueStopLossAddress"),
        "price_velocity_guard_addr": r.get("priceVelocityGuardAddress"),
        # 24h analytics
        "a_from_ts": _n(a.get("fromTs")), "a_to_ts": _n(a.get("toTs")), "a_generated_ts": _n(a.get("generatedAtTs")),
        "a_from_block": _n(a.get("fromBlock")), "a_to_block": _n(a.get("toBlock")),
        "a_fiat_available": a.get("fiatAvailable"), "a_fiat_coverage_pct": _n(a.get("fiatCoveragePct")),
        "a_fiat_status": a.get("fiatStatus"), "a_fiat_currency": a.get("fiatCurrency"),
        "a_pricing_mode": a.get("pricingMode"), "a_usd_coverage_pct": _n(a.get("usdCoveragePct")),
        "swaps_24h": _n(a.get("swapTxCount")), "transfers_24h": _n(a.get("transfers")),
        "liq_events_24h": _n(a.get("liquidityEventCount")), "liq_add_24h": _n(a.get("liquidityAddEventCount")),
        "liq_remove_24h": _n(a.get("liquidityRemoveEventCount")),
        "vol_24h": _n(a.get("volumeFiat", vb.get("24h"))), "fees_24h": _n(a.get("feesFiat")),
        "apr_24h_bps": _n(a.get("aprBps")),
    }
    for i in (0, 1):
        t = a.get(f"token{i}") or {}
        for k, name in (("liquidity", "liq"), ("volume", "vol"), ("inflow", "inflow"), ("outflow", "outflow"), ("net", "net")):
            rec[f"{name}{i}_usd"] = _n(t.get(f"{k}Fiat"))
            rec[f"{name}{i}_raw"] = t.get(f"{k}Raw")
    for w in WINDOWS:   # markout: window × horizon × 7 fields
        wd = mk.get(w) or mk.get(w.capitalize()) or {}
        rec[f"mk_{w}_from"] = _n(wd.get("fromTimestamp"))
        for h in HORIZONS:
            hd = (wd.get("byHorizon") or {}).get(h) or {}
            for src, dst in (("markoutFiat", "usd"), ("aprBps", "apr_bps"), ("pricedVolumeShare", "priced_share"),
                             ("unpricedFills", "unpriced_fills"), ("tradedLiquidityShare", "traded_liq_share"),
                             ("tradedBins", "traded_bins"), ("fundedBins", "funded_bins"),
                             ("throughTimestamp", "through_ts")):
                rec[f"mk_{w}_{h}_{dst}"] = _n(hd.get(src))
    return rec


def finish_pools(df):
    """Derived columns shared by the dashboard and the collector."""
    if df.empty:
        return df
    for c in ("spread_protocol_fee_e6", "spread_admin_fee_e6"):
        df[c.replace("_e6", "_pct")] = df[c] / 1e6 * 100
    for c in ("notional_protocol_fee_e8", "notional_admin_fee_e8"):
        df[c.replace("_e8", "_pct")] = df[c] / 1e8 * 100
    df["apr_24h_pct"] = df["apr_24h_bps"] / 100
    df["apr_7d_pct"] = df["apr_7d_bps"] / 100
    df["trading_pnl_apr_7d_pct"] = df["trading_pnl_apr_7d_bps"] / 100
    df["turnover_24h"] = np.where(df["tvl"] > 0, df["vol_24h"] / df["tvl"], np.nan)
    df["fee_yield_24h_pct"] = np.where(df["tvl"] > 0, df["fees_24h"] / df["tvl"] * 100, np.nan)
    df["age_days"] = (time.time() - df["created_ts"]) / 86400
    df["created_date"] = pd.to_datetime(df["created_ts"], unit="s", errors="coerce")
    df["paused"] = df["pause_level"].fillna(0) > 0
    df["curator"] = np.where(df["admin_username"].notna() & (df["admin_username"].astype(str) != ""),
                             df["admin_username"].astype(str), df["admin"].map(_short))
    df["label"] = df["pair"].astype(str) + " · " + df["chain"].astype(str) + " · " + df["pool"].map(_short)
    df["explorer_url"] = [EXPLORERS[c] + p if c in EXPLORERS and isinstance(p, str) else None
                          for c, p in zip(df["chain_id"], df["pool"])]
    return df


def build_pools(chains, min_tvl=0):
    """Fetch + parse every pool on every chain. Returns (pools_df, delisted_df, errors)."""
    live, dead, errors = [], [], []
    for cid, name in chains.items():
        try:
            live += [parse_pool(r, cid, name) for r in fetch_pool_rows(cid, True, min_tvl)]
        except MetricAPIError as e:
            errors.append(f"{name} ({cid}): {e}")
        try:
            dead += [parse_pool(r, cid, name) for r in fetch_pool_rows(cid, True, blacklisted=True)]
        except MetricAPIError:
            pass   # delisted list is optional
    return finish_pools(pd.DataFrame(live)), finish_pools(pd.DataFrame(dead)), errors


# ───────────────────────── Bid / ask quotes (depth) ───────────────────
def _q64(s):
    try:
        v = int(s)
    except (TypeError, ValueError):
        return np.nan
    return np.nan if v <= 0 or v >= SENTINEL_ASK else v / Q64   # sentinels mean "not quotable"


def depth_usd_at(levels, max_impact_e6, dec_in, px_in):
    """USD value of the INPUT you can pay while the marginal price stays within `max_impact_e6`
    (millionths) of the best price. Levels are bins; impact is measured at each bin's far edge."""
    if not levels or dec_in != dec_in or px_in != px_in:
        return np.nan
    best = 0
    for lv in levels:
        try:
            if float(lv.get("priceImpactE6", 0)) <= max_impact_e6:
                best = max(best, int(lv.get("cumulativeInputVolume", 0)))
        except (TypeError, ValueError):
            continue
    return best / 10 ** int(dec_in) * px_in


def depth_curve(levels, dec_in, px_in):
    """Per-bin depth as a DataFrame: price impact (%) vs cumulative input in USD."""
    rows = []
    for lv in levels or []:
        try:
            rows.append({"bin": lv.get("binIdx"), "impact_pct": float(lv.get("priceImpactE6", 0)) / 1e4,
                         "cum_usd": int(lv.get("cumulativeInputVolume", 0)) / 10 ** int(dec_in) * px_in,
                         "price": _q64(lv.get("price"))})
        except (TypeError, ValueError):
            continue
    return pd.DataFrame(rows)


def parse_quote(q, row):
    d0, d1, p0, p1 = row["dec0"], row["dec1"], row["price0"], row["price1"]
    bid, ask = _q64(q.get("bidAdj")), _q64(q.get("askAdj"))
    both = bid == bid and ask == ask
    mid = (bid + ask) / 2 if both else np.nan
    dep = q.get("depth") or {}
    bids, asks = dep.get("bids") or [], dep.get("asks") or []
    t0, t1 = _n(q.get("totalToken0Available")), _n(q.get("totalToken1Available"))
    rec = {
        "pool": row["pool"], "chain_id": row["chain_id"], "pair": row["pair"], "label": row["label"],
        "status": q.get("priceProviderStatus"), "bid": bid, "ask": ask, "mid": mid,
        "spread_bps": (ask - bid) / mid * 1e4 if both and mid > 0 else np.nan,
        "one_sided": bool(q.get("priceProviderStatus") == "healthy" and ((bid == bid) != (ask == ask))),
        "total0": t0 / 10 ** int(d0) if d0 == d0 else np.nan,
        "total1": t1 / 10 ** int(d1) if d1 == d1 else np.nan,
        "server_ts": _n(q.get("serverTs")), "bid_levels": len(bids), "ask_levels": len(asks),
        "bid_depth_full": depth_usd_at(bids, float("inf"), d0, p0),   # selling token0
        "ask_depth_full": depth_usd_at(asks, float("inf"), d1, p1),   # buying token0 (paying token1)
        "_bids": bids, "_asks": asks,
    }
    rec["total0_usd"] = rec["total0"] * p0 if p0 == p0 else np.nan
    rec["total1_usd"] = rec["total1"] * p1 if p1 == p1 else np.nan
    for band in DEPTH_BANDS:
        bp = int(round(band * 1e4))
        rec[f"bid_depth_{bp}bp"] = depth_usd_at(bids, band * 1e6, d0, p0)
        rec[f"ask_depth_{bp}bp"] = depth_usd_at(asks, band * 1e6, d1, p1)
    return rec


def fetch_quotes(pools_df, top_per_chain=100):
    """Batch bid/ask (with depth) for the top pools by TVL on each chain."""
    out = []
    if pools_df.empty:
        return pd.DataFrame()
    for cid, g in pools_df[pools_df["tvl"] > 0].groupby("chain_id"):
        g = g.sort_values("tvl", ascending=False).head(top_per_chain)
        by_addr = {str(r["pool"]).lower(): r for _, r in g.iterrows()}
        addrs = g["pool"].tolist()
        for i in range(0, len(addrs), BATCH_SIZE):
            try:
                resp = api("POST", f"/public/v1/evm/{cid}/bid_ask/batch", body={"pools": addrs[i:i + BATCH_SIZE], "depth": True})
            except MetricAPIError:
                continue
            for res in resp.get("results") or []:
                row = by_addr.get(str(res.get("poolAddress", "")).lower())
                if row is not None and res.get("quote"):
                    out.append(parse_quote(res["quote"], row))
    return pd.DataFrame(out)


def route(chain_id, token_in, token_out, amount_in=None, amount_out=None, max_routes=4, pool=None):
    """POST /route — exact-in (amount_in) or exact-out (amount_out), raw integer units as strings."""
    body = {"tokenIn": token_in, "tokenOut": token_out, "maxRoutes": int(max_routes)}
    if amount_in is not None:
        body.update(tradeType="exact_in", amountIn=str(int(amount_in)))
    else:
        body.update(tradeType="exact_out", amountOut=str(int(amount_out)))
    if pool:
        body["poolAddress"] = pool
    return api("POST", f"/public/v1/evm/{chain_id}/route", body=body, retries=2)


# ───────────────────────── Daily snapshot schema ──────────────────────
SNAPSHOT_COLS = [
    "date", "chain_id", "chain", "pool", "pair", "sym0", "sym1", "tier", "provider_status", "paused",
    "tvl", "vol_24h", "fees_24h", "apr_24h_bps", "apr_7d_bps", "trading_pnl_apr_7d_bps", "swaps_24h",
    "liq_add_24h", "liq_remove_24h", "liq0_usd", "liq1_usd", "net0_usd", "net1_usd",
    "inflow0_usd", "outflow0_usd", "inflow1_usd", "outflow1_usd", "vol_7d", "vol_30d", "vol_all",
    "mk_24h_5m_usd", "mk_24h_5m_apr_bps", "mk_7d_5m_apr_bps", "price0", "price1", "cur_bin",
    "curator", "verified_admin", "locked_pricing", "created_ts",
]
QUOTE_COLS = (["date", "chain_id", "pool", "pair", "status", "bid", "ask", "spread_bps", "total0_usd", "total1_usd",
               "bid_depth_full", "ask_depth_full"]
              + [f"{s}_depth_{int(round(b * 1e4))}bp" for b in DEPTH_BANDS for s in ("bid", "ask")])


def snapshot_from_pools(pools_df, date):
    s = pools_df.copy()
    s["date"] = pd.Timestamp(date).normalize()
    for c in SNAPSHOT_COLS:
        if c not in s.columns:
            s[c] = np.nan
    return s[SNAPSHOT_COLS]


def quotes_snapshot(quotes_df, date):
    q = quotes_df.copy()
    q["date"] = pd.Timestamp(date).normalize()
    for c in QUOTE_COLS:
        if c not in q.columns:
            q[c] = np.nan
    return q[QUOTE_COLS]
