import json
import os
import re
from decimal import Decimal
from pathlib import Path
import numpy as np
import pandas as pd
import requests
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

import metric_common as mc

# ─────────────────────────────── Config ───────────────────────────────
LOGO_URL = "https://images.cryptorank.io/coins/150x150.metric1792673928101.png"
METRIC_SITE = "https://metric.xyz/"
METRIC_X = "https://x.com/metricxyz"
TOP_N = 15
TOP_GROUPS = 6          # pairs / tokens / curators shown individually in the over-time charts
QUOTE_TOP_PER_CHAIN = 100

# Daily series per chain (TVL, volume, swaps, trading P&L, markout) straight from the Metric public API.
SERIES_URL = "https://api.metric.xyz/public/v1/stats/series"
SERIES_PARAMS = {"period": "all", "horizon": "5m"}
# Used only when a chain id from the API has no pool in the pools table (so no name is known yet).
FALLBACK_CHAIN_NAMES = {"1": "Ethereum", "56": "BNB Chain", "4663": "Robinhood Chain"}

# Daily history (written by collect_daily_snapshot.py at the end of each UTC day).
# - Local files:  data/metric_pools_daily.csv  and  data/metric_quotes_daily.csv
# - Or raw URLs:  set env vars METRIC_HISTORY_URL / METRIC_QUOTES_HISTORY_URL, e.g.
#   https://raw.githubusercontent.com/<user>/<repo>/main/data/metric_pools_daily.csv
HISTORY_PATH = Path("data/metric_pools_daily.csv")
QUOTES_PATH = Path("data/metric_quotes_daily.csv")
HISTORY_URL = os.environ.get("METRIC_HISTORY_URL", "")
QUOTES_URL = os.environ.get("METRIC_QUOTES_HISTORY_URL", "")

st.set_page_config(
    page_title="Metric Onchain Analytics Dashboard",
    page_icon=LOGO_URL,
    layout="wide",
    initial_sidebar_state="collapsed",
)

st.markdown(
    """
    <style>
    [data-testid="stSidebar"], [data-testid="collapsedControl"],
    [data-testid="stSidebarCollapsedControl"] {display: none;}
    .block-container {padding-top: 3.5rem;}
    .app-header {display: flex; align-items: center; gap: 16px; margin-bottom: 0.5rem;}
    .app-header img {width: 64px; height: 64px; object-fit: contain; border-radius: 12px; flex-shrink: 0;}
    .app-header h1 {margin: 0; padding: 0; line-height: 1.25;}
    .link-row a {text-decoration: none;}
    .link-row img {height: 18px; width: 18px; vertical-align: middle; margin-right: 6px;}
    </style>
    """,
    unsafe_allow_html=True,
)

# Larger chart titles on every Plotly chart rendered by the app.
CHART_TITLE_SIZE = 20
_plotly_chart = st.plotly_chart


# A parenthetical that is only a time window ("24h", "7d", "All time", "5m horizon" ...) stays beside the title;
# every other parenthetical (units, notes, "bubble = TVL" ...) becomes a lighter subtitle under it.
_WIN = r"(?:\d+\s?[mhdw]|all[- ]?time|daily|weekly|monthly)"
_WIN_SEG = re.compile(rf"^\s*{_WIN}(?:\s*[/&·-]\s*{_WIN})*(?:\s+horizon)?\s*$", re.I)
SUBTITLE_COLOR = "#8a949a"


def split_title(text):
    notes = []

    def _repl(m):
        segs = [x.strip() for x in m.group(1).split(",") if x.strip()]
        keep = [x for x in segs if _WIN_SEG.match(x)]
        notes.extend(x for x in segs if not _WIN_SEG.match(x))
        return f" ({', '.join(keep)})" if keep else ""

    main = re.sub(r"\s*\(([^()]*)\)", _repl, text)
    return re.sub(r"\s{2,}", " ", main).strip(), ", ".join(notes)


def _plotly_chart_big_title(fig, *args, **kwargs):
    # Same title position and same top margin on every chart, so side-by-side charts line up:
    # titles start at the same x/y and the plot areas share the same top edge.
    title = dict(x=0, xref="container", xanchor="left", y=1, yref="container", yanchor="top", pad=dict(l=8, t=18))
    raw = fig.layout.title.text if fig.layout.title is not None else None
    if raw:
        main, note = split_title(raw)
        title["text"] = main
        if note:
            title["subtitle"] = dict(text=note, font=dict(size=13, color=SUBTITLE_COLOR))
    fig.update_layout(title=title, title_font=dict(size=CHART_TITLE_SIZE), margin=dict(t=120))
    # Legends (labels) sit at the top, centred above the plot. Pies keep their own list-style legend.
    if not any(getattr(tr, "type", None) == "pie" for tr in fig.data):
        fig.update_layout(legend=dict(orientation="h", x=0.5, xanchor="center", y=1.0, yanchor="bottom",
                                      title=dict(text="")))
    # Let pie charts grow their margins so outside labels are never cut off.
    fig.update_traces(automargin=True, selector=dict(type="pie"))
    return _plotly_chart(fig, *args, **kwargs)


st.plotly_chart = _plotly_chart_big_title

WEBSITE_ICON = "https://images.cryptorank.io/coins/150x150.metric1792673928101.png"
X_ICON = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAABwAAAAcCAAAAABXZoBIAAAAqUlEQVR4AdXQEQwCUQDG8b87pFkcRmGuyfFpFB+HuZ20/DA4yndLHj17dHJ08G/V1qp7vvWjT77t28cfKlIIMS54KmPa8uli35l4WGvNtyQ7G2CmF37M7WncQe+NidKW5CyYyDhboY5kRZelLshz5OyevK0dySVZNz1iT07r0LkpbJmqdcUoJyt+VVrAxkB0NRnzKhysGQfevt++mgavfOpi844hhFjyf+4xHWjgrPr73gAAAABJRU5ErkJggg=="

# ─────────────────────────────── Colours ──────────────────────────────
THEME = "#84e0f7"           # theme colour: cards, frames and every single-colour chart
THEME_EDGE = "#3fa9c6"      # slightly darker outline so light-cyan bars stay readable
PALETTE = [THEME, "#2f6fb0", "#f2a65a", "#54a24b", "#b07aa1", "#ff9da6", "#edc948",
           "#4aa9a0", "#9d9d9d", "#9c755f", "#7f8fe0", "#d4756b"]
THEME_SCALE = [[0.0, "#d9f6fc"], [0.5, THEME], [1.0, "#0e6f8a"]]
GREEN, RED = "#54a24b", "#e45756"
TIER_COLORS = {"green": GREEN, "yellow": "#edc948", "red": RED, "unclassified": "#b8b8b8", "black": "#333333"}
STATUS_COLORS = {"healthy": GREEN, "feed_down": RED, "pool_refused": "#f58518", "pool_paused": "#edc948",
                 "unknown": "#b8b8b8"}


def pad_value_axis(fig, axis="y", pad=0.2, log=False):
    """Leave headroom on the value axis so labels placed outside the bars are not clipped
    by the edge of the chart. `axis` is the axis that carries the values ("y" or "x")."""
    vals = []
    for t in fig.data:
        v = t.y if axis == "y" else t.x
        if v is not None:
            vals += [float(x) for x in v if x is not None and not pd.isna(x)]
    if not vals:
        return fig
    upd = fig.update_yaxes if axis == "y" else fig.update_xaxes
    if log:
        pos = [x for x in vals if x > 0]
        if pos:
            upd(range=[float(np.log10(min(pos))) - 0.5, float(np.log10(max(pos))) + 0.4])
        return fig
    lo, hi = min(vals + [0.0]), max(vals + [0.0])
    span = (hi - lo) or 1.0
    upd(range=[lo - pad * span if lo < 0 else lo, hi + pad * span if hi > 0 else hi])
    return fig


def exploded_pie(s, title, color_map=None, height=430, pull=0.08, unit="Volume"):
    """Exploded pie where names and percentages live in the legend, so tiny slices never need
    outside labels (which pile up and get clipped). Only slices big enough to fit show a % inside."""
    s = s[s > 0]
    total = s.sum()

    def _pct(v):
        p = v / total * 100
        return f"{p:.2f}%" if p >= 0.01 else "<0.01%"

    labels = [f"{n} · {_pct(v)}" for n, v in s.items()]
    colors = [(color_map or {}).get(n, PALETTE[i % len(PALETTE)]) for i, n in enumerate(s.index)]
    fig = go.Figure(go.Pie(
        labels=labels, values=s.values, pull=[pull] * len(s), marker=dict(colors=colors),
        sort=False, direction="clockwise", textinfo="percent", textposition="inside",
        insidetextorientation="horizontal",
        hovertemplate="%{label}<br>" + unit + ": %{value:,.0f}<extra></extra>",
    ))
    fig.update_layout(
        title=title, height=height, showlegend=True,
        legend=dict(orientation="v", x=1.02, xanchor="left", y=0.5, yanchor="middle"),
        uniformtext=dict(minsize=11, mode="hide"),
        margin=dict(l=20, r=20, t=60, b=20),
    )
    return fig


TIER_HELP = (
    "A pool's tier describes its safeguards and permissions for public LPs - not its profitability or execution risk. "
    "No tier guarantees safety.\n\n"
    "🟢 **Green (Best Practices):** anchored pricing, a Metric-verified curator and an immutable StopLoss.\n\n"
    "🟡 **Yellow (Neutral):** passes the baseline checks but is one step short of green - either anchored pricing with an "
    "unverified curator, or any price provider with a verified curator.\n\n"
    "🔴 **Red (High Risk):** any other configuration, or a failed baseline check. In a red pool a single transaction "
    "may be able to drain it.\n\n"
    "**Unclassified:** not classified yet (for example, just created) or Metric could not verify the inputs."
)

# ─────────────────────────────── Helpers ──────────────────────────────
def show(fig):
    st.plotly_chart(fig, use_container_width=True)


def fmt_usd(n, decimals=2):
    if n is None or pd.isna(n):
        return "—"
    a = abs(n)
    for div, suf in ((1e12, "T"), (1e9, "B"), (1e6, "M"), (1e3, "K")):
        if a >= div:
            return f"${n / div:,.{decimals}f}{suf}"
    return f"${n:,.{decimals}f}"


def fmt_num(n, decimals=0):
    if n is None or pd.isna(n):
        return "—"
    return f"{n:,.{decimals}f}"


def fmt_pct(n, decimals=2):
    return "—" if n is None or pd.isna(n) else f"{n:,.{decimals}f}%"


def top_n_with_others(s: pd.Series, n=10):
    s = s.sort_values(ascending=False)
    if len(s) <= n:
        return s
    top = s.iloc[:n].copy()
    top["Others"] = s.iloc[n:].sum()
    return top


def wavg(values, weights):
    """Weighted average that ignores NaNs (used for TVL-weighted APR)."""
    v, w = pd.to_numeric(values, errors="coerce"), pd.to_numeric(weights, errors="coerce")
    ok = v.notna() & w.notna() & (w > 0)
    return float((v[ok] * w[ok]).sum() / w[ok].sum()) if ok.any() else np.nan


def hbar_top(d, value, label, title, n=TOP_N, fmt=fmt_usd, height=480, xtitle="USD", color=None, ascending_top=True):
    """Single-colour horizontal bar of the top-n rows (largest on top)."""
    d = d[d[value].notna()].sort_values(value, ascending=False).head(n).sort_values(value)
    if d.empty:
        st.info(f"No data for: {title}")
        return
    fig = px.bar(d, x=value, y=label, orientation="h", text=d[value].map(fmt),
                 color_discrete_sequence=[THEME], title=title)
    fig.update_traces(textposition="outside", cliponaxis=False, marker_line_color=THEME_EDGE, marker_line_width=0.8)
    fig.update_layout(yaxis_title=None, xaxis_title=xtitle, height=height)
    pad_value_axis(fig, "x")
    show(fig)


def signed_bar(d, x, y, title, fmt, height=430, orientation="h", xtitle=None):
    """Green/red bar chart for values that can be positive or negative."""
    d = d.dropna(subset=[x]).copy()
    if d.empty:
        st.info(f"No data for: {title}")
        return
    d["direction"] = np.where(d[x] >= 0, "Positive", "Negative")
    fig = px.bar(d.sort_values(x), x=x, y=y, orientation=orientation, color="direction",
                 color_discrete_map={"Positive": GREEN, "Negative": RED}, text=d.sort_values(x)[x].map(fmt), title=title)
    fig.update_traces(textposition="outside", cliponaxis=False)
    fig.update_layout(height=height, yaxis_title=None, xaxis_title=xtitle, showlegend=False)
    pad_value_axis(fig, "x")
    show(fig)


def stacked_over_time(d, key, title, value="volume", normalized=False, order=None, ytitle="USD", height=430, kind="bar", markers=True):
    """Daily stacked chart (bars or stacked areas; absolute or 100% normalized) from the recorded daily snapshots."""
    g = d.groupby(["day", key], as_index=False)[value].sum().sort_values("day")
    orders = {"day": sorted(g["day"].unique())}
    if order:
        orders[key] = order
    if kind == "area":
        # a chain with no row for a day (e.g. launched later) counts as 0 so stacked areas line up
        grid = pd.MultiIndex.from_product([orders["day"], g[key].unique()], names=["day", key]).to_frame(index=False)
        g = grid.merge(g, on=["day", key], how="left").fillna({value: 0})
        fig = px.area(g, x="day", y=value, color=key, title=title, color_discrete_sequence=PALETTE, category_orders=orders,
                      groupnorm="percent" if normalized else None)
        fig.update_traces(mode="lines+markers" if markers else "lines")     # markers keep a single recorded day visible
        fig.update_layout(height=height, xaxis_title=None, xaxis_type="category",
                          yaxis_title="Share of daily total (%)" if normalized else ytitle,
                          legend=dict(orientation="h", y=-0.2, title=None))
        if normalized:
            fig.update_layout(yaxis_ticksuffix="%")
        show(fig)
        return
    fig = px.bar(g, x="day", y=value, color=key, title=title, color_discrete_sequence=PALETTE, category_orders=orders)
    fig.update_layout(barmode="stack", height=height, xaxis_title=None, xaxis_type="category",
                      legend=dict(orientation="h", y=-0.2, title=None))
    if normalized:
        fig.update_layout(barnorm="percent", yaxis_title="Share of daily total (%)", yaxis_ticksuffix="%")
    else:
        fig.update_layout(yaxis_title=ytitle)
    show(fig)


CUM_COLOR = "#16a34a"   # vivid green for cumulative lines


def bar_with_cumulative(d, col, title, bar_name, line_name, ytitle, y2title):
    """Daily bars (left axis) plus a bold green cumulative line (right axis)."""
    d = d.sort_values("day")
    fig = go.Figure()
    fig.add_trace(go.Bar(x=d["day"], y=d[col], name=bar_name, marker=dict(color=THEME, line=dict(color=THEME_EDGE, width=0.8))))
    fig.add_trace(go.Scatter(x=d["day"], y=d[col].cumsum(), name=line_name, mode="lines", yaxis="y2",
                             line=dict(color=CUM_COLOR, width=3)))
    fig.update_layout(title=title, height=430, xaxis=dict(type="category", title=None), yaxis=dict(title=ytitle),
                      yaxis2=dict(title=y2title, overlaying="y", side="right", showgrid=False))
    show(fig)


def line_over_time(d, y, title, color=None, ytitle=None, height=430, ysuffix=None):
    if d.empty:
        st.info(f"No history yet for: {title}")
        return
    kw = dict(color=color, color_discrete_sequence=PALETTE) if color else dict(color_discrete_sequence=[THEME_EDGE])
    fig = px.line(d, x="day", y=y, markers=True, title=title,
                  category_orders={"day": sorted(d["day"].unique())}, **kw)
    fig.update_layout(height=height, xaxis_title=None, xaxis_type="category", yaxis_title=ytitle,
                      legend=dict(orientation="h", y=-0.2, title=None))
    if ysuffix:
        fig.update_layout(yaxis_ticksuffix=ysuffix)
    show(fig)


def group_top(d, key, value, n=TOP_GROUPS):
    """Top-n groups by total `value`; everything else becomes 'Others'. Returns (frame, order)."""
    tops = d.groupby(key)[value].sum().nlargest(n).index.tolist()
    out = d.copy()
    out[key + "_grp"] = np.where(out[key].isin(tops), out[key], "Others")
    order = tops + (["Others"] if (out[key + "_grp"] == "Others").any() else [])
    return out, order


def short(a):
    return f"{a[:6]}…{a[-4:]}" if isinstance(a, str) and len(a) > 12 else a


# ─────────────────────────── Daily history ────────────────────────────
@st.cache_data(ttl=600, show_spinner=False)
def load_history(url: str, path: str, cols: tuple) -> pd.DataFrame:
    try:
        if url:
            h = pd.read_csv(url)
        elif Path(path).exists():
            h = pd.read_csv(path)
        else:
            return pd.DataFrame(columns=list(cols))
    except Exception:
        return pd.DataFrame(columns=list(cols))
    for c in cols:
        if c not in h.columns:
            h[c] = np.nan
    h["date"] = pd.to_datetime(h["date"], errors="coerce").dt.normalize()
    return h.dropna(subset=["date"])[list(cols)]


# ─────────────────────────────── Load data ────────────────────────────
@st.cache_data(ttl=600, show_spinner="Fetching pools from the Metric API...")
def load_pools():
    chains = mc.fetch_chains()
    pools, delisted, errors = mc.build_pools(chains, min_tvl=0)
    return chains, pools, delisted, errors


@st.cache_data(ttl=300, show_spinner="Fetching order-book depth (bid/ask)...")
def load_quotes(pools_df):
    return mc.fetch_quotes(pools_df, QUOTE_TOP_PER_CHAIN)


@st.cache_data(ttl=600, show_spinner="Fetching daily series from the Metric API...")
def load_series() -> pd.DataFrame:
    """Daily per-chain series from /stats/series: one row per (chain, day). Raises on network / format errors."""
    r = requests.get(SERIES_URL, params=SERIES_PARAMS, timeout=30, headers={"User-Agent": "metric-dashboard"})
    r.raise_for_status()
    js = r.json()
    rows = []
    for cid, pts in (js.get("chains") or {}).items():
        for pt in pts or []:
            rows.append({"chain_id": str(cid), "ts": pt.get("ts"), "tvl": pt.get("tvlFiat"),
                         "volume": pt.get("volumeFiat"), "swaps": pt.get("swaps"),
                         "pnl": pt.get("tradingPnlFiat"), "markout": pt.get("markoutFiat")})
    df = pd.DataFrame(rows, columns=["chain_id", "ts", "tvl", "volume", "swaps", "pnl", "markout"])
    for c in ("ts", "tvl", "volume", "swaps", "pnl", "markout"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df = df.dropna(subset=["ts"])
    df["day"] = pd.to_datetime(df["ts"], unit="s", utc=True).dt.strftime("%Y-%m-%d")
    return df.sort_values(["day", "chain_id"]).reset_index(drop=True)


chains, p_all, delisted_all, api_errors = load_pools()
for e in api_errors:
    st.warning(f"Could not load pools for {e}")
if p_all.empty:
    st.error("No pools were returned by the Metric API. Check your connection and try again.")
    st.stop()

# ─────────────────────────────── Header ───────────────────────────────
st.markdown(
    f"""
    <div class="app-header">
        <img src="{LOGO_URL}" alt="Metric logo">
        <h1>Metric Onchain Analytics Dashboard</h1>
    </div>
    <div style="display:flex; align-items:center; gap:10px; margin:2px 0 14px 2px; font-size:16px;">
        <img src="https://pbs.twimg.com/profile_images/2060406047391559681/sA9zPNKM_400x400.jpg" style="width:25px; height:25px; border-radius:50%;">
        <span>Built by: <a href="https://x.com/0xeman_raz" target="_blank">Eman Raz</a></span>
    </div>
    """,
    unsafe_allow_html=True,
)

ABOUT_COLOR = THEME
st.markdown(
    f"""
    <div style="background:linear-gradient(180deg,#f2fcfe 0%,#d3f3fb 100%); border:1.5px solid {ABOUT_COLOR};
                border-left:6px solid {ABOUT_COLOR}; border-radius:12px; padding:14px 18px; margin:6px 0 14px 0;
                color:#1a1a1a; font-size:16px; line-height:1.6;">
        This dashboard tracks the onchain liquidity pools of <b>Metric</b> across every supported EVM chain:
        TVL, 24h / 7d / 30d / all-time volume, fees, LP yield (APR and markout), pool tiers and safeguards,
        price-provider health, curators, token flows, live order-book depth, spreads and routing, plus the daily
        history of all of it recorded over time.
    </div>
    """,
    unsafe_allow_html=True,
)

st.markdown(
    f"""
    <div class="link-row">
        <a href="{METRIC_SITE}" target="_blank"><img src="{WEBSITE_ICON}" alt="">Metric Website</a>
        &nbsp;&nbsp;|&nbsp;&nbsp;
        <a href="{METRIC_X}" target="_blank"><img src="{X_ICON}" alt="">Metric X Account</a>
    </div>
    """,
    unsafe_allow_html=True,
)

# ─────────────────────────────── Filters ──────────────────────────────
st.markdown("")
fc1, fc2, fc3 = st.columns([2, 2, 1])
chain_opts = sorted(p_all["chain"].dropna().unique().tolist())
sel_chains = fc1.multiselect("Chains", chain_opts, default=chain_opts)
tier_opts = [t for t in ("green", "yellow", "red", "unclassified") if t in set(p_all["tier"])]
sel_tiers = fc2.multiselect("Pool tier", tier_opts, default=tier_opts, help=TIER_HELP)
min_tvl = fc3.number_input("Min TVL (USD)", min_value=0.0, value=10.0, step=10.0,
                           help="The API hides pools below $10 TVL by default. Set 0 to include every pool.")

p_chain = p_all[p_all["chain"].isin(sel_chains)]
p = p_chain[p_chain["tier"].isin(sel_tiers) & (p_chain["tvl"].fillna(0) >= min_tvl)].copy()
delisted = delisted_all[delisted_all["chain"].isin(sel_chains)] if not delisted_all.empty else delisted_all
if p.empty:
    st.warning("No pools match the current filters.")
    st.stop()

# ─────────────────────────── Daily history ────────────────────────────
hist = load_history(HISTORY_URL, str(HISTORY_PATH), tuple(mc.SNAPSHOT_COLS))
today = pd.Timestamp.now(tz="UTC").tz_localize(None).normalize()
live = mc.snapshot_from_pools(p_all, today)
today_recorded = (not hist.empty) and bool((hist["date"] == today).any())
if today_recorded:
    hist_all = hist.copy()
elif hist.empty:
    hist_all = live.copy()
else:
    hist_all = pd.concat([hist, live], ignore_index=True)

_text_cols = {"date", "chain", "pool", "pair", "sym0", "sym1", "tier", "provider_status", "curator"}
_bool_cols = ["paused", "verified_admin", "locked_pricing"]
for c in mc.SNAPSHOT_COLS:
    if c in _bool_cols:
        hist_all[c] = hist_all[c].astype(str).str.lower().eq("true")
    elif c not in _text_cols:
        hist_all[c] = pd.to_numeric(hist_all[c], errors="coerce")
hist_all["date"] = pd.to_datetime(hist_all["date"])
hist_all = hist_all[hist_all["chain"].isin(sel_chains) & hist_all["tier"].isin(sel_tiers)
                    & (hist_all["tvl"].fillna(0) >= min_tvl)].copy()
hist_all["day"] = hist_all["date"].dt.strftime("%Y-%m-%d")
hist_all["pool_label"] = hist_all["pair"].astype(str) + " · " + hist_all["chain"].astype(str) + " · " + hist_all["pool"].map(short)
n_recorded_days = hist["date"].nunique() if not hist.empty else 0
n_days = hist_all["day"].nunique()

daily = (hist_all.groupby("day").agg(tvl=("tvl", "sum"), volume=("vol_24h", "sum"), fees=("fees_24h", "sum"),
                                     swaps=("swaps_24h", "sum"), vol_7d=("vol_7d", "sum"), vol_30d=("vol_30d", "sum"))
         .reset_index().sort_values("day"))

quotes_hist = load_history(QUOTES_URL, str(QUOTES_PATH), tuple(mc.QUOTE_COLS))


def prev_change(col):
    """% change of today's value vs the previous recorded day (None until 2 days exist)."""
    if len(daily) < 2:
        return None
    cur, prev = daily[col].iloc[-1], daily[col].iloc[-2]
    return (cur / prev - 1) * 100 if prev and prev > 0 else None


def lookback_change(col, days):
    """% change of a rolling-window total vs the snapshot `days` days earlier. With less history it falls back
    to the oldest recorded day and says so in the label. Returns (None, None) until two days exist."""
    d = daily[["day", col]].copy()
    d["date"] = pd.to_datetime(d["day"])
    d = d.dropna().sort_values("date")
    if len(d) < 2:
        return None, None
    last = d.iloc[-1]
    older = d[d["date"] <= last["date"] - pd.Timedelta(days=days)]
    base = older.iloc[-1] if not older.empty else d.iloc[0]
    gap = int((last["date"] - base["date"]).days)
    if gap < 1 or not base[col] > 0:
        return None, None
    return (last[col] / base[col] - 1) * 100, f"{gap}d ago"


# ─────────────────────────────── Aggregates ───────────────────────────
tvl_total = p["tvl"].sum()
vol24, fees24, swaps24 = p["vol_24h"].sum(), p["fees_24h"].sum(), p["swaps_24h"].sum()
vol7, vol30, vol_all = p["vol_7d"].sum(), p["vol_30d"].sum(), p["vol_all"].sum()
turnover = vol24 / tvl_total if tvl_total > 0 else np.nan
active_pools = int((p["vol_24h"].fillna(0) > 0).sum())
apr24_w, apr7_w, pnl7_w = (wavg(p["apr_24h_pct"], p["tvl"]), wavg(p["apr_7d_pct"], p["tvl"]),
                           wavg(p["trading_pnl_apr_7d_pct"], p["tvl"]))
green_share = p.loc[p["tier"] == "green", "tvl"].sum() / tvl_total * 100 if tvl_total > 0 else np.nan
verified_share = p.loc[p["verified_admin"], "tvl"].sum() / tvl_total * 100 if tvl_total > 0 else np.nan
healthy_n = int((p["provider_status"] == "healthy").sum())

chain_agg = (p.groupby("chain").agg(pools=("pool", "count"), tvl=("tvl", "sum"), volume=("vol_24h", "sum"),
                                    fees=("fees_24h", "sum"), swaps=("swaps_24h", "sum"), vol_7d=("vol_7d", "sum"),
                                    vol_30d=("vol_30d", "sum"), vol_all=("vol_all", "sum"))
             .reset_index().sort_values("tvl", ascending=False).reset_index(drop=True))
chain_order = chain_agg["chain"].tolist()
CHAIN_COLORS = {c: PALETTE[i % len(PALETTE)] for i, c in enumerate(chain_order)}

# ── Daily series from the Metric API (market-wide and per chain) ──
def _cid(x):
    try:
        return str(int(float(x)))
    except (TypeError, ValueError):
        return str(x)


series_err = None
try:
    api_raw = load_series()
except Exception as e:                      # network / JSON problems must not break the whole dashboard
    api_raw, series_err = pd.DataFrame(), str(e)

if not api_raw.empty:
    _id_name = {_cid(a): b for a, b in p_all[["chain_id", "chain"]].dropna().drop_duplicates().itertuples(index=False)}
    api_raw["chain"] = api_raw["chain_id"].map(lambda c: _id_name.get(_cid(c)) or FALLBACK_CHAIN_NAMES.get(_cid(c)) or f"Chain {c}")
    api_sel = api_raw[api_raw["chain"].isin(sel_chains)].copy()           # respects the Chains filter
    api_order = chain_order + [c for c in sorted(api_sel["chain"].unique()) if c not in chain_order]
    api_daily = (api_sel.groupby("day", as_index=False)[["tvl", "volume", "swaps", "pnl", "markout"]].sum()
                 .sort_values("day").reset_index(drop=True))
else:
    api_sel, api_order, api_daily = pd.DataFrame(), chain_order, pd.DataFrame()
api_ok = not api_daily.empty

# ─────────────────────────────── KPIs ─────────────────────────────────
CARD_COLOR = THEME          # KPI theme colour
NEUTRAL_SUB = "#0b5d73"     # dark teal for labels / footnotes (readable on the light cyan card)
POS_COLOR = "#16a34a"       # green for positive change
NEG_COLOR = "#dc2626"       # red for negative change


def kpi_card(col, label: str, value: str, sub: str = None, sub_color: str = NEUTRAL_SUB):
    """Bold KPI card with an #84e0f7 colour pattern; `sub` is the footnote under the value."""
    sub_html = (f'<div style="font-size:14px; font-weight:700; color:{sub_color}; margin-top:2px;">{sub}</div>'
                if sub else '<div style="font-size:14px; margin-top:2px;">&nbsp;</div>')
    col.markdown(
        f"""
<div style="background:linear-gradient(180deg,#f2fcfe 0%,#c4eefa 100%); border:1.5px solid {CARD_COLOR};
            border-left:6px solid {CARD_COLOR}; border-radius:14px; padding:14px 16px; margin-bottom:14px;
            box-shadow:0 2px 8px rgba(132,224,247,0.40); height:140px; box-sizing:border-box;">
  <div style="font-size:14px; font-weight:700; color:{NEUTRAL_SUB};">{label}</div>
  <div style="font-size:28px; font-weight:800; color:#1a1a1a; line-height:1.25; word-break:break-word;">{value}</div>
  {sub_html}
</div>
""",
        unsafe_allow_html=True,
    )


def change_sub(chg, label: str):
    """Footnote text + colour for a % change: green if positive, red if negative."""
    if chg is None or pd.isna(chg):
        return "Δ builds up with daily snapshots", "#6b7280"
    arrow = "▲" if chg > 0 else "▼" if chg < 0 else "●"
    color = POS_COLOR if chg > 0 else NEG_COLOR if chg < 0 else "#6b7280"
    return f"{arrow} {chg:+.2f}% vs {label}", color


def section_header(title: str):
    """Full-width heading card with the same colour pattern as the KPI cards."""
    safe_title = title.replace("&", "&amp;")
    st.markdown(
        f"""
<div style="background:linear-gradient(180deg,#f2fcfe 0%,#c4eefa 100%); border:1.5px solid {CARD_COLOR};
            border-left:6px solid {CARD_COLOR}; border-radius:14px; padding:16px 22px; margin:10px 0 16px 0;
            box-shadow:0 2px 8px rgba(132,224,247,0.40); width:100%; box-sizing:border-box;">
  <div style="font-size:26px; font-weight:800; color:#1a1a1a; line-height:1.3;">{safe_title}</div>
</div>
""",
        unsafe_allow_html=True,
    )


PREV = "previous recorded day"
# Row 1 — TVL / Volume / Fees / Swaps
r1 = st.columns(4)
txt, clr = change_sub(prev_change("tvl"), PREV)
kpi_card(r1[0], "Total TVL", fmt_usd(tvl_total), txt, clr)
txt, clr = change_sub(prev_change("volume"), PREV)
kpi_card(r1[1], "Volume (24h)", fmt_usd(vol24), txt, clr)
txt, clr = change_sub(prev_change("fees"), PREV)
kpi_card(r1[2], "Fees (24h)", fmt_usd(fees24), txt, clr)
kpi_card(r1[3], "Swaps (24h)", fmt_num(swaps24), f"{active_pools:,} pools with volume")

# Row 2 — Volume windows / turnover
r2 = st.columns(4)
_c7, _l7 = lookback_change("vol_7d", 7)
txt, clr = change_sub(_c7, _l7 or "7d ago")
kpi_card(r2[0], "Volume (7d)", fmt_usd(vol7), txt, clr)
_c30, _l30 = lookback_change("vol_30d", 30)
txt, clr = change_sub(_c30, _l30 or "30d ago")
kpi_card(r2[1], "Volume (30d)", fmt_usd(vol30), txt, clr)
kpi_card(r2[2], "All-Time Volume", fmt_usd(vol_all), "Since each pool's launch")
kpi_card(r2[3], "Capital Turnover (24h)", f"{turnover:.2f}x" if pd.notna(turnover) else "—", "24h volume ÷ TVL")

# Row 3 — Pools / chains / yield
r3 = st.columns(4)
kpi_card(r3[0], "Pools", f"{len(p):,}", f"{len(p_chain):,} incl. dust · {len(delisted):,} delisted")
kpi_card(r3[1], "Chains", f"{p['chain'].nunique():,}", ", ".join(chain_order[:3]))
kpi_card(r3[2], "LP APR (24h, TVL-weighted)", fmt_pct(apr24_w), f"7d: {fmt_pct(apr7_w)}")
kpi_card(r3[3], "Trading P&L APR (7d)", fmt_pct(pnl7_w), "TVL-weighted, LP trading result")

# Row 4 — Safety
r4 = st.columns(4)
kpi_card(r4[0], "Green-Tier TVL Share", fmt_pct(green_share, 1), f"{int((p['tier'] == 'green').sum()):,} green pools")
kpi_card(r4[1], "Verified-Curator TVL Share", fmt_pct(verified_share, 1), f"{int(p['verified_admin'].sum()):,} verified pools")
kpi_card(r4[2], "Healthy Price Feeds", f"{healthy_n:,} / {len(p):,}", f"{healthy_n / len(p) * 100:.1f}% of pools")
kpi_card(r4[3], "Locked-Pricing Pools", f"{int(p['locked_pricing'].sum()):,}", f"{int(p['paused'].sum()):,} paused")

# Row 5 — Ecosystem & history
r5 = st.columns(4)
_tok = pd.concat([p[["chain_id", "token0"]].rename(columns={"token0": "t"}), p[["chain_id", "token1"]].rename(columns={"token1": "t"})])
kpi_card(r5[0], "Unique Tokens", f"{_tok.drop_duplicates().shape[0]:,}", f"{p['pair'].nunique():,} unique pairs")
kpi_card(r5[1], "Curators", f"{p['curator'].nunique():,}", f"{p['verified_admin'].sum():,} pools by verified curators")
kpi_card(r5[2], "Avg Daily Volume (recorded)", fmt_usd(daily["volume"].mean()) if n_days else "—",
         f"Over {n_days} recorded day(s)")
kpi_card(r5[3], "Recorded Days", f"{n_recorded_days:,}", "Daily snapshots stored" if n_recorded_days else "Run the daily collector")

if n_days < 2:
    st.caption("Over-time charts fill up as the daily snapshots accumulate (collect_daily_snapshot.py, once per UTC day).")

st.divider()

# ════════════════════════════ Overview ═══════════════════════════════
section_header("Market Overview")
if series_err:
    st.warning(f"Could not load the daily series from the Metric API: {series_err}")
elif not api_ok:
    st.info("The Metric API returned no daily series for the selected chains.")
else:
    c1, c2 = st.columns(2)
    with c1:
        fig = go.Figure(go.Scatter(x=api_daily["day"], y=api_daily["tvl"], mode="lines", fill="tozeroy", name="TVL",
                                   line=dict(color=THEME_EDGE, width=2), fillcolor="rgba(132,224,247,0.55)"))
        fig.update_layout(title="TVL Over Time", height=430, showlegend=False,
                          xaxis=dict(type="category", title=None), yaxis=dict(title="TVL (USD)"))
        show(fig)
    with c2:
        bar_with_cumulative(api_daily, "volume", "Trading Volume Over Time", "Volume", "Total Volume",
                            "Volume (USD, daily)", "Total Volume (USD, cumulative)")
    c1, c2 = st.columns(2)
    with c1:
        bar_with_cumulative(api_daily, "swaps", "Number of Swaps Over Time", "Swaps", "Total Swaps",
                            "Swaps (daily)", "Total Swaps (cumulative)")
    with c2:
        fig = go.Figure()
        fig.add_trace(go.Scatter(x=api_daily["day"], y=api_daily["markout"], name="Markout", mode="lines",
                                 line=dict(color=THEME_EDGE, width=2.5)))
        fig.add_trace(go.Scatter(x=api_daily["day"], y=api_daily["pnl"], name="Trading P&L", mode="lines",
                                 line=dict(color=PALETTE[2], width=2.5)))
        fig.update_layout(title="Markout and Trading P&L Over Time", height=430,
                          xaxis=dict(type="category", title=None), yaxis=dict(title="USD (markout at 5m horizon)"))
        show(fig)

section_header("Market by Chain")
c1, c2 = st.columns([3, 2])
with c1:
    hbar_top(p, "tvl", "label", "Top Pools by TVL")
with c2:
    s = top_n_with_others(chain_agg.set_index("chain")["tvl"], 10)
    fig = px.pie(names=s.index, values=s.values, hole=0.55, color_discrete_sequence=PALETTE, title="TVL Share by Chain")
    fig.update_traces(textposition="inside", textinfo="percent+label")
    fig.update_layout(height=480, showlegend=False)
    show(fig)

if api_ok:
    c1, c2 = st.columns(2)
    with c1:
        stacked_over_time(api_sel, "chain", "Trading Volume by Chain Over Time", value="volume", order=api_order)
    with c2:
        stacked_over_time(api_sel, "chain", "Normalized Trading Volume by Chain Over Time", value="volume",
                          normalized=True, order=api_order)
    c1, c2 = st.columns(2)
    with c1:
        stacked_over_time(api_sel, "chain", "TVL by Chain Over Time", value="tvl", order=api_order, kind="area", markers=False)
    with c2:
        stacked_over_time(api_sel, "chain", "Each Chain's Share of Total TVL Over Time", value="tvl", order=api_order,
                          kind="area", normalized=True, markers=False)
    c1, c2 = st.columns(2)
    with c1:
        stacked_over_time(api_sel, "chain", "Swaps by Chain Over Time", value="swaps", order=api_order, ytitle="Swaps")
    with c2:
        stacked_over_time(api_sel, "chain", "Normalized Swaps by Chain Over Time", value="swaps",
                          normalized=True, order=api_order)
else:
    st.info("By-chain daily charts need the Metric API series, which is unavailable right now.")

# Fees are not part of the /stats/series API, so these two keep using the recorded daily snapshots.
c1, c2 = st.columns(2)
with c1:
    stacked_over_time(hist_all, "chain", "Fees by Chain Over Time", value="fees_24h", order=chain_order)
with c2:
    stacked_over_time(hist_all, "chain", "Normalized Fees by Chain Over Time", value="fees_24h",
                      normalized=True, order=chain_order)

c1, c2, c3 = st.columns(3)
with c1:
    d = chain_agg.melt(id_vars="chain", value_vars=["volume", "vol_7d", "vol_30d"], var_name="window", value_name="usd")
    d["window"] = d["window"].map({"volume": "24h", "vol_7d": "7d", "vol_30d": "30d"})
    fig = px.bar(d, x="chain", y="usd", color="window", barmode="group", color_discrete_sequence=[THEME, "#2f6fb0", "#f2a65a"],
                 title="Trading Volume by Chain (24h / 7d / 30d)")
    fig.update_layout(height=430, xaxis_title=None, yaxis_title="Volume (USD)", legend=dict(orientation="h", y=1.12, title=None))
    show(fig)
with c2:
    sa = chain_agg.set_index("chain")["vol_all"]
    if (sa > 0).any():
        show(exploded_pie(sa, "All-Time Volume Share by Chain", CHAIN_COLORS, unit="Volume (USD)"))
with c3:
    if api_ok:
        sw = api_sel.groupby("chain")["swaps"].sum().reindex(api_order).dropna()      # all history from the API
        if (sw > 0).any():
            show(exploded_pie(sw, "All-Time Swap Share by Chain", CHAIN_COLORS, unit="Swaps"))

c1, c2 = st.columns(2)
with c1:
    act = hist_all.groupby("day").agg(Pools=("pool", "count"), Active=("vol_24h", lambda s_: int((s_.fillna(0) > 0).sum()))).reset_index()
    act = act.melt(id_vars="day", var_name="kind", value_name="pools")
    act["kind"] = act["kind"].map({"Pools": "Listed pools", "Active": "Pools with 24h volume"})
    line_over_time(act, "pools", "Listed vs Active Pools Over Time", color="kind", ytitle="Pools")
with c2:
    t = daily.assign(turnover=np.where(daily["tvl"] > 0, daily["volume"] / daily["tvl"], np.nan))
    line_over_time(t, "turnover", "Capital Turnover Over Time (Volume ÷ TVL)", ytitle="x")

WINDOW_COLS = {"24h": "vol_24h", "7d": "vol_7d", "30d": "vol_30d", "All time": "vol_all"}
win = st.radio("Volume window", list(WINDOW_COLS), horizontal=True)
vcol = WINDOW_COLS[win]
c1, c2 = st.columns([3, 2])
with c1:
    hbar_top(p, vcol, "label", f"Top Pools by Volume ({win})")
with c2:
    sp = top_n_with_others(p.groupby("pair")[vcol].sum(), 10)
    if (sp > 0).any():
        show(exploded_pie(sp, f"Volume Share by Pair ({win})", unit="Volume (USD)", height=480))

c1, c2 = st.columns(2)
with c1:
    tm = p[p["tvl"] > 0]
    fig = px.treemap(tm, path=["chain", "pair", "label"], values="tvl", color="tvl", color_continuous_scale=THEME_SCALE,
                     title="TVL Treemap (Chain → Pair → Pool)")
    fig.update_traces(texttemplate="<b>%{label}</b><br>%{value:$,.0f}", textposition="middle center")
    fig.update_layout(height=450, coloraxis_showscale=False)
    show(fig)
with c2:
    tm = p[p["vol_24h"] > 0]
    if not tm.empty:
        fig = px.treemap(tm, path=["chain", "pair", "label"], values="vol_24h", color="vol_24h", color_continuous_scale=THEME_SCALE,
                         title="24h Volume Treemap (Chain → Pair → Pool)")
        fig.update_traces(texttemplate="<b>%{label}</b><br>%{value:$,.0f}", textposition="middle center")
        fig.update_layout(height=450, coloraxis_showscale=False)
        show(fig)

CHAIN_LOGOS = {
    "ethereum": "https://images.cryptorank.io/coins/150x150.ethereum1765201517428.png",
    "bsc": "https://images.cryptorank.io/coins/150x150.bnb1732530324407.png",
    "robinhood": "https://images.cryptorank.io/coins/150x150.robinhood_chain1771327492835.png",
}


def chain_logo(name):
    n = str(name).lower()
    for key, url in CHAIN_LOGOS.items():
        if key in n:
            return url
    return "https://images.cryptorank.io/coins/150x150.bnb1732530324407.png" if "bnb" in n else None


st.subheader("Chain Summary")
st.dataframe(
    chain_agg.assign(share=chain_agg["tvl"] / tvl_total * 100, logo=chain_agg["chain"].map(chain_logo))[
        ["logo", "chain", "pools", "tvl", "volume", "vol_7d", "vol_30d", "vol_all", "fees", "swaps", "share"]].rename(columns={
        "logo": "Logo", "chain": "Chain", "pools": "Pools", "tvl": "TVL (USD)", "volume": "Volume 24h (USD)", "vol_7d": "Volume 7d (USD)",
        "vol_30d": "Volume 30d (USD)", "vol_all": "All-Time Volume (USD)", "fees": "Fees 24h (USD)", "swaps": "Swaps 24h",
        "share": "TVL Share %"}),
    use_container_width=True, hide_index=True,
    column_config={
        "Logo": st.column_config.ImageColumn("Logo", width="small"),
        "TVL (USD)": st.column_config.NumberColumn(format="$%.0f"), "Volume 24h (USD)": st.column_config.NumberColumn(format="$%.0f"),
        "Volume 7d (USD)": st.column_config.NumberColumn(format="$%.0f"), "Volume 30d (USD)": st.column_config.NumberColumn(format="$%.0f"),
        "All-Time Volume (USD)": st.column_config.NumberColumn(format="$%.0f"), "Fees 24h (USD)": st.column_config.NumberColumn(format="$%.2f"),
        "Swaps 24h": st.column_config.NumberColumn(format="%.0f"),
        "TVL Share %": st.column_config.ProgressColumn(format="%.2f%%", min_value=0, max_value=100),
    },
)

st.divider()

# ═════════════════════════════ Pairs ═════════════════════════════════
section_header("Pair Analysis")
pair_agg = (p.groupby("pair").agg(pools=("pool", "count"), chains=("chain", "nunique"), tvl=("tvl", "sum"),
                                  vol_24h=("vol_24h", "sum"), vol_7d=("vol_7d", "sum"), vol_30d=("vol_30d", "sum"),
                                  vol_all=("vol_all", "sum"), fees_24h=("fees_24h", "sum"), swaps_24h=("swaps_24h", "sum"))
            .reset_index().sort_values("tvl", ascending=False).reset_index(drop=True))
pair_agg["share_tvl"] = pair_agg["tvl"] / tvl_total * 100
pair_agg["share_vol"] = pair_agg["vol_24h"] / vol24 * 100 if vol24 > 0 else 0.0

c1, c2 = st.columns(2)
with c1:
    hbar_top(pair_agg, "tvl", "pair", f"Top {min(TOP_N, len(pair_agg))} Pairs by TVL (all pools of the pair)")
with c2:
    d = pair_agg.head(TOP_N)
    fig = px.bar(d, x="pair", y="pools", color="chains", color_continuous_scale=THEME_SCALE,
                 title="Pools per Pair (color = # chains)")
    fig.update_layout(height=480, xaxis_title=None, yaxis_title="Pools")
    show(fig)

hp, porder = group_top(hist_all, "pair", "vol_24h")
c1, c2 = st.columns(2)
with c1:
    stacked_over_time(hp, "pair_grp", "Volume by Pair Over Time", value="vol_24h", order=porder)
with c2:
    stacked_over_time(hp, "pair_grp", "Normalized Volume by Pair Over Time", value="vol_24h", normalized=True, order=porder)
hp2, porder2 = group_top(hist_all, "pair", "tvl")
c1, c2 = st.columns(2)
with c1:
    stacked_over_time(hp2, "pair_grp", "TVL by Pair Over Time", value="tvl", order=porder2, kind="area")
with c2:
    stacked_over_time(hp2, "pair_grp", "Normalized TVL by Pair Over Time", value="tvl", normalized=True, order=porder2)

hm = p.pivot_table(index="pair", columns="chain", values="tvl", aggfunc="sum", fill_value=0)
if not hm.empty and (hm.values > 0).any():
    hm = hm.reindex(index=pair_agg["pair"].head(TOP_N).tolist()).fillna(0)
    fig = px.imshow(np.log10(hm.replace(0, np.nan)), aspect="auto", color_continuous_scale=THEME_SCALE,
                    labels=dict(color="log10(TVL)"), title="Heatmap — Pair × Chain TVL (log10)")
    fig.update_layout(height=450)
    show(fig)

st.subheader("Pair Summary")
st.dataframe(
    pair_agg.rename(columns={"pair": "Pair", "pools": "Pools", "chains": "Chains", "tvl": "TVL (USD)",
                             "vol_24h": "Volume 24h (USD)", "vol_7d": "Volume 7d (USD)", "vol_30d": "Volume 30d (USD)",
                             "vol_all": "All-Time Volume (USD)", "fees_24h": "Fees 24h (USD)", "swaps_24h": "Swaps 24h",
                             "share_tvl": "TVL Share %", "share_vol": "Volume Share 24h %"}),
    use_container_width=True, hide_index=True,
    column_config={
        **{k: st.column_config.NumberColumn(format="$%.0f") for k in ("TVL (USD)", "Volume 24h (USD)", "Volume 7d (USD)",
                                                                       "Volume 30d (USD)", "All-Time Volume (USD)")},
        "Fees 24h (USD)": st.column_config.NumberColumn(format="$%.2f"),
        "Swaps 24h": st.column_config.NumberColumn(format="%.0f"),
        "TVL Share %": st.column_config.ProgressColumn(format="%.2f%%", min_value=0, max_value=100),
        "Volume Share 24h %": st.column_config.ProgressColumn(format="%.2f%%", min_value=0, max_value=100),
    },
)

st.divider()

# ═════════════════════════ Tokens & Flows ════════════════════════════
section_header("Token Liquidity & Flows")


def _side(i):
    return pd.DataFrame({
        "chain": p["chain"], "pool": p["pool"], "token": p[f"sym{i}"].fillna("?"), "address": p[f"token{i}"],
        "logo": p[f"logo{i}"], "price": p[f"price{i}"], "tvl": p[f"liq{i}_usd"], "inflow": p[f"inflow{i}_usd"],
        "outflow": p[f"outflow{i}_usd"], "net": p[f"net{i}_usd"],
    })


tok = pd.concat([_side(0), _side(1)], ignore_index=True)
tok_agg = (tok.groupby("token").agg(pools=("pool", "nunique"), chains=("chain", "nunique"), price=("price", "mean"),
                                    tvl=("tvl", "sum"), inflow=("inflow", "sum"), outflow=("outflow", "sum"), net=("net", "sum"),
                                    logo=("logo", "first"))
           .reset_index().sort_values("tvl", ascending=False).reset_index(drop=True))

c1, c2 = st.columns(2)
with c1:
    hbar_top(tok_agg, "tvl", "token", "Top Tokens by Pooled Liquidity (USD)")
with c2:
    st_ = top_n_with_others(tok_agg.set_index("token")["tvl"], 10)
    if (st_ > 0).any():
        show(exploded_pie(st_, "Pooled Liquidity Share by Token", unit="TVL (USD)", height=480))

c1, c2 = st.columns(2)
with c1:
    nd = tok_agg.reindex(tok_agg["net"].abs().sort_values(ascending=False).index).head(TOP_N)
    signed_bar(nd, "net", "token", "Net Token Flow into Pools (24h)", lambda v: fmt_usd(v), xtitle="Net flow (USD)")
with c2:
    d = tok_agg.assign(total=tok_agg["inflow"].fillna(0) + tok_agg["outflow"].fillna(0)).nlargest(10, "total")
    d = d.melt(id_vars="token", value_vars=["inflow", "outflow"], var_name="side", value_name="usd")
    d["side"] = d["side"].map({"inflow": "Inflow", "outflow": "Outflow"})
    fig = px.bar(d, x="token", y="usd", color="side", barmode="group", color_discrete_map={"Inflow": GREEN, "Outflow": RED},
                 title="Token Inflow vs Outflow (24h)")
    fig.update_layout(height=430, xaxis_title=None, yaxis_title="USD", legend=dict(orientation="h", y=1.12, title=None))
    show(fig)
st.caption("Inflow = value of the token paid into pools by swaps and deposits; outflow = value paid out. "
           "Net flow > 0 means pools accumulated the token over the last 24h.")

ht = pd.concat([
    hist_all[["day", "sym0", "liq0_usd", "net0_usd"]].set_axis(["day", "token", "tvl", "net"], axis=1),
    hist_all[["day", "sym1", "liq1_usd", "net1_usd"]].set_axis(["day", "token", "tvl", "net"], axis=1)], ignore_index=True)
ht["token"] = ht["token"].fillna("?")
htk, torder = group_top(ht, "token", "tvl")
c1, c2 = st.columns(2)
with c1:
    stacked_over_time(htk, "token_grp", "Pooled Liquidity by Token Over Time", value="tvl", order=torder)
with c2:
    stacked_over_time(htk, "token_grp", "Normalized Pooled Liquidity by Token Over Time", value="tvl", normalized=True, order=torder)
c1, c2 = st.columns(2)
with c1:
    stacked_over_time(htk, "token_grp", "Net Token Flow Over Time (USD)", value="net", order=torder)
with c2:
    ev = hist_all.groupby("day").agg(Adds=("liq_add_24h", "sum"), Removes=("liq_remove_24h", "sum")).reset_index()
    ev = ev.melt(id_vars="day", var_name="event", value_name="count")
    fig = px.bar(ev, x="day", y="count", color="event", barmode="group", color_discrete_map={"Adds": GREEN, "Removes": RED},
                 title="Liquidity Add / Remove Events Over Time", category_orders={"day": sorted(ev["day"].unique())})
    fig.update_layout(height=430, xaxis_title=None, xaxis_type="category", yaxis_title="Events",
                      legend=dict(orientation="h", y=1.12, title=None))
    show(fig)

st.subheader("Token Summary")
st.dataframe(
    tok_agg.rename(columns={"logo": "Logo", "token": "Token", "pools": "Pools", "chains": "Chains", "price": "Price (USD)",
                            "tvl": "Pooled Liquidity (USD)", "inflow": "Inflow 24h (USD)", "outflow": "Outflow 24h (USD)",
                            "net": "Net Flow 24h (USD)"})[["Logo", "Token", "Pools", "Chains", "Price (USD)", "Pooled Liquidity (USD)",
                                                          "Inflow 24h (USD)", "Outflow 24h (USD)", "Net Flow 24h (USD)"]],
    use_container_width=True, hide_index=True,
    column_config={"Logo": st.column_config.ImageColumn("Logo", width="small"),
                   "Price (USD)": st.column_config.NumberColumn(format="$%.4f"),
                   **{k: st.column_config.NumberColumn(format="$%.0f") for k in
                      ("Pooled Liquidity (USD)", "Inflow 24h (USD)", "Outflow 24h (USD)", "Net Flow 24h (USD)")}},
)

st.divider()

# ═══════════════════════ Pool Creation & Lifecycle ═══════════════════
section_header("Pool Creation & Lifecycle")
cr = p_chain.dropna(subset=["created_date"]).copy()
if not cr.empty:
    cr["week"] = cr["created_date"].dt.to_period("W").dt.start_time
    wk = cr.groupby(["week", "chain"]).size().reset_index(name="pools")
    c1, c2 = st.columns(2)
    with c1:
        fig = px.bar(wk, x="week", y="pools", color="chain", color_discrete_map=CHAIN_COLORS, title="New Pools per Week (by chain)")
        fig.update_layout(height=430, xaxis_title=None, yaxis_title="New pools", legend=dict(orientation="h", y=-0.2, title=None))
        show(fig)
    with c2:
        cum = cr.groupby("week").size().cumsum().reset_index(name="pools")
        fig = px.area(cum, x="week", y="pools", color_discrete_sequence=[THEME], title="Cumulative Pools Created")
        fig.update_traces(line_color=THEME_EDGE)
        fig.update_layout(height=430, xaxis_title=None, yaxis_title="Pools")
        show(fig)
    bins = [0, 7, 30, 90, 180, 365, np.inf]
    names = ["< 1 week", "1–4 weeks", "1–3 months", "3–6 months", "6–12 months", "> 1 year"]
    pa = p.assign(age=pd.cut(p["age_days"], bins=bins, labels=names)).groupby("age", observed=False).agg(
        tvl=("tvl", "sum"), volume=("vol_24h", "sum"), pools=("pool", "count")).reset_index()
    c1, c2 = st.columns(2)
    with c1:
        fig = px.bar(pa, x="age", y="tvl", color_discrete_sequence=[THEME], text=pa["tvl"].map(fmt_usd), title="TVL by Pool Age")
        fig.update_traces(textposition="outside", cliponaxis=False, marker_line_color=THEME_EDGE, marker_line_width=0.8)
        fig.update_layout(height=430, xaxis_title=None, yaxis_title="TVL (USD)")
        pad_value_axis(fig, "y")
        show(fig)
    with c2:
        fig = px.bar(pa, x="age", y="volume", color_discrete_sequence=[THEME], text=pa["volume"].map(fmt_usd),
                     title="24h Volume by Pool Age")
        fig.update_traces(textposition="outside", cliponaxis=False, marker_line_color=THEME_EDGE, marker_line_width=0.8)
        fig.update_layout(height=430, xaxis_title=None, yaxis_title="Volume (USD)")
        pad_value_axis(fig, "y")
        show(fig)
    st.subheader("Newest Pools")
    st.dataframe(
        p.sort_values("created_ts", ascending=False).head(20).assign(
            Created=lambda d: d["created_date"].dt.strftime("%Y-%m-%d %H:%M"))[
            ["Created", "chain", "pair", "pool", "tier", "tvl", "vol_24h", "curator"]].rename(columns={
                "chain": "Chain", "pair": "Pair", "pool": "Pool", "tier": "Tier", "tvl": "TVL (USD)",
                "vol_24h": "Volume 24h (USD)", "curator": "Curator"}),
        use_container_width=True, hide_index=True,
        column_config={"TVL (USD)": st.column_config.NumberColumn(format="$%.0f"),
                       "Volume 24h (USD)": st.column_config.NumberColumn(format="$%.0f")},
    )

st.divider()

# ═══════════════════════ LP Yield & Markout ══════════════════════════
section_header("LP Yield & Markout")
c1, c2 = st.columns(2)
with c1:
    d = p[(p["tvl"] > 0) & p["apr_7d_pct"].notna()]
    if not d.empty:
        fig = px.scatter(d, x="tvl", y="apr_7d_pct", size=d["vol_24h"].fillna(0).clip(lower=1), color="tier",
                         color_discrete_map=TIER_COLORS, hover_name="label", log_x=True, size_max=45,
                         title="APR (7d) vs TVL (bubble = 24h volume)")
        fig.update_layout(height=450, xaxis_title="TVL (USD, log)", yaxis_title="APR 7d (%)",
                          legend=dict(orientation="h", y=1.1, title=None))
        show(fig)
with c2:
    d = p[(p["vol_24h"] > 0) & (p["tvl"] > 0)]
    if not d.empty:
        fig = px.scatter(d, x="turnover_24h", y="fee_yield_24h_pct", size=d["tvl"].clip(lower=1), color="tier",
                         color_discrete_map=TIER_COLORS, hover_name="label", log_x=True, size_max=45,
                         title="Fee Yield vs Capital Turnover (24h, bubble = TVL)")
        fig.update_layout(height=450, xaxis_title="Turnover = Volume ÷ TVL (log)", yaxis_title="Fees ÷ TVL, 24h (%)",
                          legend=dict(orientation="h", y=1.1, title=None))
        show(fig)

c1, c2 = st.columns(2)
with c1:
    d = p.nlargest(TOP_N, "tvl").melt(id_vars="label", value_vars=["apr_24h_pct", "apr_7d_pct", "trading_pnl_apr_7d_pct"],
                                       var_name="metric", value_name="pct")
    d["metric"] = d["metric"].map({"apr_24h_pct": "LP APR 24h", "apr_7d_pct": "LP APR 7d", "trading_pnl_apr_7d_pct": "Trading P&L APR 7d"})
    fig = px.bar(d, x="label", y="pct", color="metric", barmode="group", color_discrete_sequence=[THEME, "#2f6fb0", "#f2a65a"],
                 title=f"APR Comparison — Top {min(TOP_N, len(p))} Pools by TVL")
    fig.update_layout(height=480, xaxis_title=None, yaxis_title="APR (%)", legend=dict(orientation="h", y=1.12, title=None),
                      margin=dict(b=160))
    show(fig)
with c2:
    d = p[p["apr_24h_pct"].notna() & (p["tvl"] > 0)]
    if not d.empty:
        cap = d["apr_24h_pct"].quantile(0.98)
        fig = px.histogram(d[d["apr_24h_pct"] <= cap], x="apr_24h_pct", nbins=30, color_discrete_sequence=[THEME],
                           title="Distribution of 24h APR across Pools (top 2% outliers hidden)")
        fig.update_traces(marker_line_color=THEME_EDGE, marker_line_width=0.8)
        fig.update_layout(height=480, xaxis_title="APR 24h (%)", yaxis_title="Pools", margin=dict(b=160))
        show(fig)

st.subheader("Markout — what LPs keep after trades")
mc1, mc2 = st.columns(2)
mk_win = mc1.radio("Markout window", list(mc.WINDOWS), index=1, horizontal=True)
mk_hor = mc2.radio("Markout horizon", list(mc.HORIZONS), index=1, horizontal=True)
mk = f"mk_{mk_win}_{mk_hor}_"
c1, c2 = st.columns(2)
with c1:
    signed_bar(p.assign(v=p[mk + "apr_bps"] / 100).nlargest(TOP_N, "tvl"), "v", "label",
               f"Markout APR by Pool ({mk_win}, {mk_hor} horizon)", lambda v: f"{v:+.1f}%", height=480, xtitle="Markout APR (%)")
with c2:
    signed_bar(p.nlargest(TOP_N, "tvl"), mk + "usd", "label",
               f"Markout P&L by Pool ({mk_win}, {mk_hor} horizon)", lambda v: fmt_usd(v), height=480, xtitle="Markout (USD)")

c1, c2 = st.columns(2)
with c1:
    rows = [{"window": w, "horizon": h, "markout": p[f"mk_{w}_{h}_usd"].sum()} for w in mc.WINDOWS for h in mc.HORIZONS]
    d = pd.DataFrame(rows)
    fig = px.bar(d, x="window", y="markout", color="horizon", barmode="group", color_discrete_sequence=[THEME, "#2f6fb0", "#f2a65a"],
                 title="Total Markout P&L by Window and Horizon (all pools, USD)")
    fig.update_layout(height=430, xaxis_title=None, yaxis_title="Markout (USD)", legend=dict(orientation="h", y=1.12, title=None))
    show(fig)
with c2:
    top = p.nlargest(TOP_N, "tvl")
    hm = pd.DataFrame({f"{w} · {h}": top.set_index("label")[f"mk_{w}_{h}_apr_bps"] / 100 for w in mc.WINDOWS for h in mc.HORIZONS})
    if hm.notna().any().any():
        fig = px.imshow(hm, aspect="auto", color_continuous_scale="RdYlGn", color_continuous_midpoint=0,
                        labels=dict(color="Markout APR %"), title="Markout APR Heatmap — Top Pools × Window · Horizon")
        fig.update_layout(height=430)
        show(fig)

c1, c2 = st.columns(2)
with c1:
    d = p[p[mk + "traded_liq_share"].notna() & (p["tvl"] > 0)]
    if not d.empty:
        fig = px.scatter(d, x=mk + "traded_liq_share", y=mk + "apr_bps", size=d["tvl"].clip(lower=1), hover_name="label",
                         color_discrete_sequence=[THEME_EDGE], size_max=40,
                         title=f"Markout APR vs Traded-Liquidity Share ({mk_win}, {mk_hor})")
        fig.update_layout(height=430, xaxis_title="Share of liquidity that traded", yaxis_title="Markout APR (bps)")
        show(fig)
with c2:
    d = p[p[mk + "priced_share"].notna()].nlargest(TOP_N, "tvl")
    if not d.empty:
        d = d.assign(priced=d[mk + "priced_share"] * 100)
        hbar_top(d, "priced", "label", f"Priced Volume Share by Pool ({mk_win}, {mk_hor})", fmt=lambda v: f"{v:.1f}%", xtitle="% of volume priced")

c1, c2 = st.columns(2)
with c1:
    d = daily[["day"]].merge(
        hist_all.groupby("day").apply(lambda g: wavg(g["apr_24h_bps"] / 100, g["tvl"]), include_groups=False).rename("apr").reset_index(),
        on="day", how="left")
    line_over_time(d, "apr", "TVL-Weighted LP APR Over Time (24h)", ytitle="APR (%)", ysuffix="%")
with c2:
    d = hist_all.groupby("day").agg(markout=("mk_24h_5m_usd", "sum")).reset_index()
    fig = px.bar(d, x="day", y="markout", color_discrete_sequence=[THEME], title="Total 24h Markout P&L Over Time (5m horizon)",
                 category_orders={"day": sorted(d["day"].unique())})
    fig.update_traces(marker_line_color=THEME_EDGE, marker_line_width=0.8)
    fig.update_layout(height=430, xaxis_title=None, xaxis_type="category", yaxis_title="Markout (USD)")
    show(fig)
st.caption("Markout compares each fill with the market price a short time later (1m / 5m / 30m): positive markout means "
           "LPs kept their edge, negative means they were traded against. Traded-liquidity share is the fraction of funded "
           "liquidity that actually traded; Markout APR is annualised on that traded liquidity, so it can be very large.")

st.divider()

# ═══════════════════════ Fees & Curators ═════════════════════════════
section_header("Fees & Curators")
c1, c2 = st.columns(2)
with c1:
    d = p[(p["tvl"] > 0)].assign(curator_status=lambda x: np.where(x["verified_admin"], "Verified", "Unverified"))
    fig = px.scatter(d, x="spread_protocol_fee_pct", y="spread_admin_fee_pct", size=d["tvl"].clip(lower=1), color="curator_status",
                     color_discrete_map={"Verified": THEME_EDGE, "Unverified": "#f2a65a"}, hover_name="label", size_max=40,
                     title="Spread Fee Settings — Protocol vs Curator (bubble = TVL)")
    fig.update_layout(height=430, xaxis_title="Protocol spread fee (%)", yaxis_title="Curator spread fee (%)",
                      legend=dict(orientation="h", y=1.1, title=None))
    show(fig)
with c2:
    d = pd.DataFrame({
        "Setting": ["Protocol spread fee > 0", "Curator spread fee > 0", "Protocol notional fee > 0", "Curator notional fee > 0"],
        "Pools": [int((p["spread_protocol_fee_pct"] > 0).sum()), int((p["spread_admin_fee_pct"] > 0).sum()),
                  int((p["notional_protocol_fee_pct"] > 0).sum()), int((p["notional_admin_fee_pct"] > 0).sum())]})
    fig = px.bar(d, x="Setting", y="Pools", text="Pools", color_discrete_sequence=[THEME], title="Pools by Fee Type Enabled")
    fig.update_traces(textposition="outside", cliponaxis=False, marker_line_color=THEME_EDGE, marker_line_width=0.8)
    fig.update_layout(height=430, xaxis_title=None, yaxis_title="Pools")
    pad_value_axis(fig, "y")
    show(fig)

cur = (p.groupby("curator").agg(pools=("pool", "count"), verified=("verified_admin", "max"), tvl=("tvl", "sum"),
                                vol_24h=("vol_24h", "sum"), vol_7d=("vol_7d", "sum"), fees_24h=("fees_24h", "sum"),
                                apr=("apr_7d_pct", "mean"), chains=("chain", "nunique"))
       .reset_index().sort_values("tvl", ascending=False).reset_index(drop=True))
c1, c2 = st.columns(2)
with c1:
    hbar_top(cur, "tvl", "curator", "Top Curators by TVL")
with c2:
    hbar_top(cur, "vol_24h", "curator", "Top Curators by 24h Volume")

c1, c2 = st.columns(2)
with c1:
    v = p.assign(kind=np.where(p["verified_admin"], "Verified curators", "Unverified curators")).groupby("kind")["tvl"].sum()
    if (v > 0).any():
        fig = px.pie(names=v.index, values=v.values, hole=0.55, color=v.index,
                     color_discrete_map={"Verified curators": THEME, "Unverified curators": "#f2a65a"}, title="TVL by Curator Verification")
        fig.update_traces(textinfo="percent+label")
        fig.update_layout(height=430, showlegend=False)
        show(fig)
with c2:
    hc, corder = group_top(hist_all, "curator", "vol_24h")
    stacked_over_time(hc, "curator_grp", "Volume by Curator Over Time", value="vol_24h", order=corder)

st.subheader("Curator Summary")
st.dataframe(
    cur.rename(columns={"curator": "Curator", "pools": "Pools", "verified": "Verified", "tvl": "TVL (USD)", "vol_24h": "Volume 24h (USD)",
                        "vol_7d": "Volume 7d (USD)", "fees_24h": "Fees 24h (USD)", "apr": "Avg APR 7d %", "chains": "Chains"}),
    use_container_width=True, hide_index=True,
    column_config={"TVL (USD)": st.column_config.NumberColumn(format="$%.0f"),
                   "Volume 24h (USD)": st.column_config.NumberColumn(format="$%.0f"),
                   "Volume 7d (USD)": st.column_config.NumberColumn(format="$%.0f"),
                   "Fees 24h (USD)": st.column_config.NumberColumn(format="$%.2f"),
                   "Avg APR 7d %": st.column_config.NumberColumn(format="%.2f%%")},
)

st.divider()

# ═════════════════════ Risk, Safeguards & Pool Quality ═══════════════
section_header("Risk, Safeguards & Pool Quality")
st.markdown(
    f"""
    <div style="background:linear-gradient(180deg,#f2fcfe 0%,#d3f3fb 100%); border:1.5px solid {THEME};
                border-left:6px solid {THEME}; border-radius:12px; padding:14px 18px; margin:0 0 14px 0;
                color:#1a1a1a; font-size:15px; line-height:1.7;">
        Every Metric pool gets a colour <b>tier</b> that describes its <b>safeguards and permissions for public LPs</b> —
        not its profitability or execution risk, and no tier guarantees safety.<br>
        🟢 <b>Green (Best Practices):</b> anchored pricing (an oracle limits the curator's quotes), a Metric-verified curator and an
        immutable StopLoss.<br>
        🟡 <b>Yellow (Neutral):</b> passes the baseline checks but one step short of green — anchored pricing with an unverified
        curator, or any price provider with a verified curator.<br>
        🔴 <b>Red (High Risk):</b> any other configuration or a failed baseline check; in a red pool a single transaction may be able
        to drain it.<br>
        ⚪ <b>Unclassified:</b> not classified yet (e.g. just created) or Metric could not verify the inputs.<br>
        <span style="color:#555;">Baseline checks: an immutable price provider, bins no wider than 1%, an initialized StopLoss
        (drawdown ≤ 15%, daily decay ≤ 15%) that can never be changed, and no extension that can block withdrawals. The
        reason codes below show why a pool is not green.</span>
    </div>
    """,
    unsafe_allow_html=True,
)
c1, c2 = st.columns(2)
with c1:
    t = p["tier"].value_counts()
    fig = px.pie(names=t.index, values=t.values, hole=0.55, color=t.index, color_discrete_map=TIER_COLORS, title="Pools by Tier")
    fig.update_traces(textinfo="percent+label+value")
    fig.update_layout(height=430, showlegend=False)
    show(fig)
with c2:
    t = p.groupby("tier")["tvl"].sum()
    if (t > 0).any():
        fig = px.pie(names=t.index, values=t.values, hole=0.55, color=t.index, color_discrete_map=TIER_COLORS, title="TVL by Tier")
        fig.update_traces(textinfo="percent+label")
        fig.update_layout(height=430, showlegend=False)
        show(fig)

c1, c2 = st.columns(2)
with c1:
    tt = hist_all.groupby(["day", "tier"], as_index=False)["tvl"].sum()
    fig = px.bar(tt, x="day", y="tvl", color="tier", color_discrete_map=TIER_COLORS, title="TVL by Tier Over Time",
                 category_orders={"day": sorted(tt["day"].unique())})
    fig.update_layout(barmode="stack", height=430, xaxis_title=None, xaxis_type="category", yaxis_title="TVL (USD)",
                      legend=dict(orientation="h", y=-0.2, title=None))
    show(fig)
with c2:
    rc = p.explode("reason_list")["reason_list"].dropna()
    rc = rc[rc != ""].value_counts().rename_axis("reason").reset_index(name="pools")
    if not rc.empty:
        fig = px.bar(rc.sort_values("pools"), x="pools", y="reason", orientation="h", text="pools", color_discrete_sequence=[THEME],
                     title="Why Pools Are Not Green (reason codes)")
        fig.update_traces(textposition="outside", cliponaxis=False, marker_line_color=THEME_EDGE, marker_line_width=0.8)
        fig.update_layout(height=430, yaxis_title=None, xaxis_title="Pools")
        pad_value_axis(fig, "x")
        show(fig)
    else:
        st.info("No reason codes reported for the selected pools.")

c1, c2 = st.columns(2)
with c1:
    s_ = p["provider_status"].fillna("unknown").value_counts()
    fig = px.bar(s_.rename_axis("status").reset_index(name="pools"), x="status", y="pools", color="status",
                 color_discrete_map=STATUS_COLORS, text="pools", title="Price Provider Status (pools)")
    fig.update_traces(textposition="outside", cliponaxis=False)
    fig.update_layout(height=430, xaxis_title=None, yaxis_title="Pools", showlegend=False)
    pad_value_axis(fig, "y")
    show(fig)
with c2:
    up = hist_all.assign(ok=(hist_all["provider_status"] == "healthy").astype(float) * hist_all["tvl"].fillna(0))
    up = up.groupby("day").agg(ok=("ok", "sum"), tvl=("tvl", "sum")).reset_index()
    up["healthy_share"] = np.where(up["tvl"] > 0, up["ok"] / up["tvl"] * 100, np.nan)
    line_over_time(up, "healthy_share", "TVL Share with a Healthy Price Feed Over Time", ytitle="% of TVL", ysuffix="%")

c1, c2 = st.columns(2)
with c1:
    pt = p["provider_type"].fillna("unknown").value_counts()
    fig = px.pie(names=pt.index, values=pt.values, hole=0.5, color_discrete_sequence=PALETTE, title="Price Provider Type")
    fig.update_traces(textinfo="percent+label+value")
    fig.update_layout(height=430, showlegend=False)
    show(fig)
with c2:
    flags = {"Locked pricing": p["locked_pricing"].sum(), "Paused": p["paused"].sum(),
             "Deposit allowlist": p["deposit_allowlist"].sum(), "Pending provider change": p["pending_provider_change"].sum(),
             "Stop-loss extension": p["has_stop_loss"].sum(), "Price-velocity extension": p["has_price_velocity"].sum(),
             "Verified curator": p["verified_admin"].sum()}
    d = pd.DataFrame({"Feature": list(flags), "Pools": [int(v) for v in flags.values()]})
    fig = px.bar(d.sort_values("Pools"), x="Pools", y="Feature", orientation="h", text="Pools", color_discrete_sequence=[THEME],
                 title="Safeguards & Access Controls (pools with the feature)")
    fig.update_traces(textposition="outside", cliponaxis=False, marker_line_color=THEME_EDGE, marker_line_width=0.8)
    fig.update_layout(height=430, yaxis_title=None, xaxis_title="Pools")
    pad_value_axis(fig, "x")
    show(fig)

c1, c2 = st.columns(2)
with c1:
    d = p[p["has_stop_loss"] & (p["tvl"] > 0)]
    if not d.empty:
        fig = px.scatter(d, x="sl_drawdown_pct", y="sl_decay_pct_day", size=d["tvl"].clip(lower=1), color="tier",
                         color_discrete_map=TIER_COLORS, hover_name="label", size_max=40,
                         title="Stop-Loss Settings — Drawdown vs Decay (bubble = TVL)")
        fig.update_layout(height=430, xaxis_title="Drawdown trigger (%)", yaxis_title="Decay (% per day)",
                          legend=dict(orientation="h", y=1.1, title=None))
        show(fig)
    else:
        st.info("No pool in the selection uses the stop-loss extension.")
with c2:
    d = p[p["has_price_velocity"]]
    if not d.empty:
        fig = px.histogram(d, x="pv_max_change_pct_block", nbins=20, color_discrete_sequence=[THEME],
                           title="Price-Velocity Guard — Max Price Change per Block")
        fig.update_traces(marker_line_color=THEME_EDGE, marker_line_width=0.8)
        fig.update_layout(height=430, xaxis_title="Max change per block (%)", yaxis_title="Pools")
        show(fig)
    else:
        st.info("No pool in the selection uses the price-velocity extension.")

c1, c2 = st.columns(2)
with c1:
    d = p[p["provider_type"].eq("anchored")]
    d = d.melt(id_vars="label", value_vars=["p_base_max_staleness", "p_quote_max_staleness"], var_name="side", value_name="secs")
    d = d.dropna(subset=["secs"])
    if not d.empty:
        d["side"] = d["side"].map({"p_base_max_staleness": "Base feed", "p_quote_max_staleness": "Quote feed"})
        fig = px.histogram(d, x="secs", color="side", barmode="overlay", nbins=20, color_discrete_sequence=[THEME, "#2f6fb0"],
                           title="Anchored Providers — Max Feed Staleness")
        fig.update_layout(height=430, xaxis_title="Seconds", yaxis_title="Pools", legend=dict(orientation="h", y=1.1, title=None))
        show(fig)
    else:
        st.info("No anchored price providers in the selection.")
with c2:
    d = p.assign(cd=p["cooldown_secs"]).dropna(subset=["cd"])
    never = int(p["cooldown_never"].sum())
    if not d.empty:
        fig = px.histogram(d, x="cd", nbins=20, color_discrete_sequence=[THEME],
                           title=f"Price-Provider Change Cooldown ({never} pools can never change)")
        fig.update_traces(marker_line_color=THEME_EDGE, marker_line_width=0.8)
        fig.update_layout(height=430, xaxis_title="Cooldown (seconds)", yaxis_title="Pools")
        show(fig)
    else:
        st.info(f"{never} pool(s) have a provider that can never change (no finite cooldown).")

st.subheader("Delisted (Blacklisted) Pools")
if delisted is not None and not delisted.empty:
    st.dataframe(
        delisted[["chain", "pair", "pool", "tvl", "vol_all", "created_date", "curator", "tier"]].rename(columns={
            "chain": "Chain", "pair": "Pair", "pool": "Pool", "tvl": "TVL (USD)", "vol_all": "All-Time Volume (USD)",
            "created_date": "Created", "curator": "Curator", "tier": "Tier"}),
        use_container_width=True, hide_index=True,
        column_config={"TVL (USD)": st.column_config.NumberColumn(format="$%.0f"),
                       "All-Time Volume (USD)": st.column_config.NumberColumn(format="$%.0f")},
    )
else:
    st.info("No delisted pools were returned for the selected chains.")

st.divider()

# ═══════════════════════ Liquidity & Depth ═══════════════════════════
section_header("Liquidity, Order Book Depth & Routing")
quotes = load_quotes(p_all[["chain_id", "pool", "pair", "label", "tvl", "dec0", "dec1", "price0", "price1"]])


def depth_chart(qrow, prow, title):
    """Cumulative depth (USD you can trade) against price impact, bids vs asks."""
    b = mc.depth_curve(qrow["_bids"], prow["dec0"], prow["price0"])
    a = mc.depth_curve(qrow["_asks"], prow["dec1"], prow["price1"])
    fig = go.Figure()
    if not b.empty:
        fig.add_trace(go.Scatter(x=b["impact_pct"], y=b["cum_usd"], name="Bids (sell token0)", mode="lines+markers",
                                 line=dict(color=GREEN, shape="hv"), fill="tozeroy", fillcolor="rgba(84,162,75,0.15)"))
    if not a.empty:
        fig.add_trace(go.Scatter(x=a["impact_pct"], y=a["cum_usd"], name="Asks (buy token0)", mode="lines+markers",
                                 line=dict(color=RED, shape="hv"), fill="tozeroy", fillcolor="rgba(228,87,86,0.15)"))
    fig.update_layout(title=title, height=450, xaxis_title="Price impact (%)", yaxis_title="Cumulative size (USD)",
                      legend=dict(orientation="h", y=1.1, title=None))
    show(fig)


q = pd.DataFrame()
if quotes.empty:
    st.info("Live bid/ask quotes are not available right now, so the depth and spread charts are hidden. "
            "The route simulator below still works.")
else:
    q = quotes.merge(p[["chain_id", "pool", "chain", "tvl", "tier", "sym0", "sym1"]], on=["chain_id", "pool"], how="inner")
    if q.empty:
        st.info("No quoted pools match the current filters.")

if not q.empty:
    default_band = 0.01 if 0.01 in mc.DEPTH_BANDS else mc.DEPTH_BANDS[len(mc.DEPTH_BANDS) // 2]
    band = st.select_slider("Depth band (distance from price)", options=mc.DEPTH_BANDS, value=default_band,
                            format_func=lambda b_: f"±{b_ * 100:g}%")
    bp = int(round(band * 1e4))
    q["bid_d"], q["ask_d"] = q[f"bid_depth_{bp}bp"], q[f"ask_depth_{bp}bp"]

    k = st.columns(4)
    kpi_card(k[0], "Quoted Pools", f"{len(q):,}", f"Top {QUOTE_TOP_PER_CHAIN} per chain by TVL")
    kpi_card(k[1], f"Total Bid Depth (±{band * 100:g}%)", fmt_usd(q["bid_d"].sum()), "Selling token0")
    kpi_card(k[2], f"Total Ask Depth (±{band * 100:g}%)", fmt_usd(q["ask_d"].sum()), "Buying token0")
    kpi_card(k[3], "Median Spread", f"{q['spread_bps'].median():.2f} bps" if q["spread_bps"].notna().any() else "—",
             f"{int(q['one_sided'].sum()):,} one-sided pools")

    c1, c2 = st.columns(2)
    with c1:
        dd = q[(q["bid_d"].fillna(0) > 0) | (q["ask_d"].fillna(0) > 0)].copy()
        if not dd.empty:
            dd["total"] = dd["bid_d"].fillna(0) + dd["ask_d"].fillna(0)
            dd = dd.nlargest(TOP_N, "total")
            order = dd.sort_values("total")["label"].tolist()
            m = dd.melt(id_vars="label", value_vars=["bid_d", "ask_d"], var_name="side", value_name="usd")
            m["side"] = m["side"].map({"bid_d": "Bids", "ask_d": "Asks"})
            m["usd"] = m["usd"].fillna(0)
            fig = px.bar(m, x="usd", y="label", color="side", barmode="group", orientation="h",
                         color_discrete_map={"Bids": GREEN, "Asks": RED}, category_orders={"label": order},
                         title=f"Order Book Depth within ±{band * 100:g}%")
            fig.update_layout(height=520, yaxis_title=None, xaxis_title="Depth (USD)", legend=dict(orientation="h", y=1.1, title=None))
            show(fig)
        else:
            st.info("No order-book depth is available for the selected band.")
    with c2:
        sp_ = q[q["spread_bps"].notna() & (q["spread_bps"] > 0)].nlargest(TOP_N, "tvl").sort_values("spread_bps")
        if not sp_.empty:
            fig = px.bar(sp_, x="spread_bps", y="label", orientation="h", color_discrete_sequence=[THEME], log_x=True,
                         text=sp_["spread_bps"].map(lambda v: f"{v:.2f} bps"), title="Bid-Ask Spread by Pool (bps, log scale)")
            fig.update_traces(textposition="outside", cliponaxis=False, marker_line_color=THEME_EDGE, marker_line_width=0.8)
            fig.update_layout(height=520, yaxis_title=None, xaxis_title="Spread (bps)")
            pad_value_axis(fig, "x", log=True)
            show(fig)

    c1, c2 = st.columns(2)
    with c1:
        d = q.nlargest(TOP_N, "tvl").melt(id_vars="label", value_vars=["total0_usd", "total1_usd"], var_name="side", value_name="usd")
        d["side"] = d["side"].map({"total0_usd": "Token0 available", "total1_usd": "Token1 available"})
        fig = px.bar(d, x="label", y="usd", color="side", barmode="stack", color_discrete_sequence=[THEME, "#2f6fb0"],
                     title="Tradable Inventory per Pool (USD, top by TVL)")
        fig.update_layout(height=480, xaxis_title=None, yaxis_title="USD", legend=dict(orientation="h", y=1.12, title=None),
                          margin=dict(b=160))
        show(fig)
    with c2:
        sc = q["status"].fillna("unknown").value_counts()
        fig = px.pie(names=sc.index, values=sc.values, hole=0.55, color=sc.index, color_discrete_map=STATUS_COLORS,
                     title="Quote Status of Quoted Pools")
        fig.update_traces(textinfo="percent+label+value")
        fig.update_layout(height=480, showlegend=False)
        show(fig)

    # ── depth & spread history (recorded quotes) + today's live quotes
    qh = quotes_hist.copy()
    q_live = mc.quotes_snapshot(quotes, today)
    if qh.empty:
        qh = q_live
    elif not (qh["date"] == today).any():
        qh = pd.concat([qh, q_live], ignore_index=True)
    for c in mc.QUOTE_COLS:
        if c not in ("date", "pool", "pair", "status"):
            qh[c] = pd.to_numeric(qh[c], errors="coerce")
    qh = qh.dropna(subset=["chain_id"])
    qh["chain"] = qh["chain_id"].astype(int).map(chains)
    qh = qh[qh["chain"].isin(sel_chains)].copy()
    qh["day"] = pd.to_datetime(qh["date"]).dt.strftime("%Y-%m-%d")
    c1, c2 = st.columns(2)
    with c1:
        d = qh.groupby("day").agg(Bids=(f"bid_depth_{bp}bp", "sum"), Asks=(f"ask_depth_{bp}bp", "sum")).reset_index()
        d = d.melt(id_vars="day", var_name="side", value_name="usd")
        fig = px.bar(d, x="day", y="usd", color="side", barmode="group", color_discrete_map={"Bids": GREEN, "Asks": RED},
                     title=f"Order Book Depth Over Time (±{band * 100:g}%, quoted pools)",
                     category_orders={"day": sorted(d["day"].unique())})
        fig.update_layout(height=430, xaxis_title=None, xaxis_type="category", yaxis_title="Depth (USD)",
                          legend=dict(orientation="h", y=1.12, title=None))
        show(fig)
    with c2:
        d = qh.groupby(["day", "chain"], as_index=False)["spread_bps"].median()
        line_over_time(d, "spread_bps", "Median Bid-Ask Spread Over Time (bps)", color="chain", ytitle="Spread (bps)")

    st.subheader("Depth Curve")
    qs = q.sort_values("tvl", ascending=False)
    pick = st.selectbox("Pool", qs["label"].tolist(), key="depth_pool")
    qr = qs[qs["label"] == pick].iloc[0]
    pr = p[(p["pool"] == qr["pool"]) & (p["chain_id"] == qr["chain_id"])].iloc[0]
    k = st.columns(4)
    kpi_card(k[0], "Best Bid", f"{qr['bid']:,.6g}" if pd.notna(qr["bid"]) else "—", f"{pr['sym1']} per {pr['sym0']}")
    kpi_card(k[1], "Best Ask", f"{qr['ask']:,.6g}" if pd.notna(qr["ask"]) else "—", f"{pr['sym1']} per {pr['sym0']}")
    kpi_card(k[2], "Spread", f"{qr['spread_bps']:.2f} bps" if pd.notna(qr["spread_bps"]) else "—", f"Status: {qr['status']}")
    kpi_card(k[3], "Tradable Inventory", fmt_usd((qr["total0_usd"] or 0) + (qr["total1_usd"] or 0)),
             f"{fmt_num(qr['total0'], 4)} {pr['sym0']} · {fmt_num(qr['total1'], 2)} {pr['sym1']}")
    depth_chart(qr, pr, f"Depth Curve — {pr['pair']} ({pr['chain']})")
    st.caption("Depth = size you can trade before the marginal price has moved by the given impact. Prices are quoted as "
               "token1 per whole token0; a pool whose price provider is not healthy returns no usable quote.")

    st.subheader("Quote Table")
    qt = q.sort_values("tvl", ascending=False)[["chain", "pair", "pool", "status", "bid", "ask", "spread_bps", "total0_usd", "total1_usd",
                                                 "bid_depth_10bp", "ask_depth_10bp", "bid_depth_100bp", "ask_depth_100bp",
                                                 "bid_depth_500bp", "ask_depth_500bp", "bid_levels", "ask_levels"]]
    st.dataframe(qt.rename(columns={"chain": "Chain", "pair": "Pair", "pool": "Pool", "status": "Status", "bid": "Bid", "ask": "Ask",
                                    "spread_bps": "Spread (bps)", "total0_usd": "Token0 Inventory (USD)", "total1_usd": "Token1 Inventory (USD)",
                                    "bid_depth_10bp": "Bid ±0.1% (USD)", "ask_depth_10bp": "Ask ±0.1% (USD)",
                                    "bid_depth_100bp": "Bid ±1% (USD)", "ask_depth_100bp": "Ask ±1% (USD)",
                                    "bid_depth_500bp": "Bid ±5% (USD)", "ask_depth_500bp": "Ask ±5% (USD)",
                                    "bid_levels": "Bid Bins", "ask_levels": "Ask Bins"}),
                 use_container_width=True, hide_index=True,
                 column_config={"Spread (bps)": st.column_config.NumberColumn(format="%.2f"),
                                **{c_: st.column_config.NumberColumn(format="$%.0f") for c_ in
                                   ("Token0 Inventory (USD)", "Token1 Inventory (USD)", "Bid ±0.1% (USD)", "Ask ±0.1% (USD)",
                                    "Bid ±1% (USD)", "Ask ±1% (USD)", "Bid ±5% (USD)", "Ask ±5% (USD)")}})

# ── Route simulator (POST /route)
st.subheader("Swap Route Simulator")
st.caption("Finds and prices the best route live through the Metric routing API (direct, one-hop and split routes).")
rc = st.columns(4)
rchain = rc[0].selectbox("Chain", chain_opts, key="route_chain")
pc = p_all[p_all["chain"] == rchain]
_t = pd.concat([pc[["token0", "sym0", "dec0", "price0"]].set_axis(["addr", "sym", "dec", "price"], axis=1),
                pc[["token1", "sym1", "dec1", "price1"]].set_axis(["addr", "sym", "dec", "price"], axis=1)])
_t = _t.dropna(subset=["addr"]).drop_duplicates("addr")
_t["label"] = _t["sym"].fillna("?") + " (" + _t["addr"].map(short) + ")"
_t = _t.drop_duplicates("label").sort_values("sym").reset_index(drop=True)
tmap = _t.set_index("label")
tlabels = _t["label"].tolist()
if len(tlabels) >= 2:
    t_in = rc[1].selectbox("Token in", tlabels, index=0, key="route_in")
    t_out = rc[2].selectbox("Token out", tlabels, index=1, key="route_out")
    mode = rc[3].radio("Trade type", ["Exact in", "Exact out"], horizontal=True, key="route_mode")
    rc2 = st.columns(3)
    amt = rc2[0].number_input("Amount (token units)", min_value=0.0, value=1.0, format="%.6f", key="route_amt")
    max_routes = rc2[1].slider("Max routes", 1, 4, 3, key="route_max")
    pool_opts = ["Any pool"] + pc.sort_values("tvl", ascending=False)["pool"].tolist()
    pool_pick = rc2[2].selectbox("Restrict to pool (optional)", pool_opts, key="route_pool")
    cid = int(pc["chain_id"].iloc[0])
    ti, to = tmap.loc[t_in], tmap.loc[t_out]
    dec_in = int(ti["dec"]) if pd.notna(ti["dec"]) else 18
    dec_out = int(to["dec"]) if pd.notna(to["dec"]) else 18
    raw = lambda x, d_: int(Decimal(str(x)) * (Decimal(10) ** d_))   # exact conversion to base units

    if st.button("Find best route", key="route_go"):
        try:
            kw = dict(amount_in=raw(amt, dec_in)) if mode == "Exact in" else dict(amount_out=raw(amt, dec_out))
            res = mc.route(cid, ti["addr"], to["addr"], max_routes=max_routes,
                           pool=None if pool_pick == "Any pool" else pool_pick, **kw)
            st.session_state["route_res"] = {"res": res, "dec_in": dec_in, "dec_out": dec_out, "sym_in": ti["sym"], "sym_out": to["sym"]}
        except Exception as e:   # no_route / insufficient_liquidity / token_disabled come back as 422
            st.session_state["route_res"] = {"error": str(e)}

    rr = st.session_state.get("route_res")
    if rr and "error" in rr:
        st.warning(f"Route not available: {rr['error']}")
    elif rr:
        res = rr["res"]
        routes = res.get("routes") or []
        rows = []
        for i, r_ in enumerate(routes, 1):
            ain, aout = r_.get("amountIn"), r_.get("amountOut")
            rows.append({
                "Route": i, "Type": r_.get("routeType"), "Legs": len(r_.get("legs") or []),
                f"Amount in ({rr['sym_in']})": float(ain) / 10 ** rr["dec_in"] if ain is not None else None,
                f"Amount out ({rr['sym_out']})": float(aout) / 10 ** rr["dec_out"] if aout is not None else None,
                "Effective price (raw Q64.64 ÷ 2^64)": float(r_["effectivePriceX64"]) / mc.Q64 if r_.get("effectivePriceX64") else None,
                "Price impact %": float(r_["priceImpactE6"]) / 1e4 if r_.get("priceImpactE6") is not None else None,
            })
        if rows:
            st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)
        else:
            st.info("The API returned no routes for this request.")
        with st.expander("Raw API response"):
            st.json(res)

    # price-impact curve: the same swap at several USD sizes
    if st.button("Run price-impact curve (4 requests)", key="curve_go"):
        pts = []
        for usd in (100, 1_000, 10_000, 100_000):
            try:
                if not ti["price"] or ti["price"] != ti["price"]:
                    raise ValueError("no USD price for the input token")
                r_ = mc.route(cid, ti["addr"], to["addr"], amount_in=raw(usd / ti["price"], dec_in), max_routes=1)
                best = (r_.get("routes") or [{}])[0]
                imp = best.get("priceImpactE6")
                pts.append({"size_usd": usd, "impact_pct": float(imp) / 1e4 if imp is not None else np.nan, "type": best.get("routeType")})
            except Exception:
                pts.append({"size_usd": usd, "impact_pct": np.nan, "type": None})
        st.session_state["curve"] = {"pts": pd.DataFrame(pts), "title": f"{ti['sym']} → {to['sym']} ({rchain})"}
    cv = st.session_state.get("curve")
    if cv is not None and cv["pts"]["impact_pct"].notna().any():
        fig = px.line(cv["pts"], x="size_usd", y="impact_pct", markers=True, log_x=True, color_discrete_sequence=[THEME_EDGE],
                      title=f"Price Impact vs Trade Size — {cv['title']}")
        fig.update_layout(height=430, xaxis_title="Trade size (USD, log)", yaxis_title="Price impact (%)")
        show(fig)
    elif cv is not None:
        st.info("No route could be priced for those sizes (no route, insufficient liquidity or a disabled token).")
else:
    st.info("This chain needs at least two tokens to simulate a route.")

st.divider()

# ═════════════════════════ Pool Explorer ═════════════════════════════
section_header("Pool Explorer")
labels = p.sort_values("tvl", ascending=False)["label"].tolist()
choice = st.selectbox("Select a pool", labels, key="explorer_pool")
r = p[p["label"] == choice].iloc[0]

k = st.columns(4)
kpi_card(k[0], "TVL", fmt_usd(r["tvl"]), f"{r['sym0']}: {fmt_usd(r['liq0_usd'])} · {r['sym1']}: {fmt_usd(r['liq1_usd'])}")
kpi_card(k[1], "Volume (24h)", fmt_usd(r["vol_24h"]), f"7d: {fmt_usd(r['vol_7d'])} · 30d: {fmt_usd(r['vol_30d'])}")
kpi_card(k[2], "Fees (24h)", fmt_usd(r["fees_24h"]), f"{fmt_num(r['swaps_24h'])} swaps")
kpi_card(k[3], "APR (24h / 7d)", f"{fmt_pct(r['apr_24h_pct'], 1)} / {fmt_pct(r['apr_7d_pct'], 1)}",
         f"Trading P&L APR 7d: {fmt_pct(r['trading_pnl_apr_7d_pct'], 1)}")
k = st.columns(4)
kpi_card(k[0], "Tier", str(r["tier"]).title(), r["reason_codes"] or "No open reason codes")
kpi_card(k[1], "Price Provider", str(r["provider_status"]), f"{r['provider_type']} · locked: {'yes' if r['locked_pricing'] else 'no'}")
kpi_card(k[2], "Curator", str(r["curator"]), "Verified ✔" if r["verified_admin"] else "Unverified")
kpi_card(k[3], "Age", f"{r['age_days']:.0f} days" if pd.notna(r["age_days"]) else "—",
         pd.to_datetime(r["created_date"]).strftime("Created %Y-%m-%d") if pd.notna(r["created_date"]) else None)
if r["explorer_url"]:
    st.markdown(f"[View pool contract on the block explorer ↗]({r['explorer_url']})")

ph = hist_all[(hist_all["pool"] == r["pool"]) & (hist_all["chain_id"] == r["chain_id"])].sort_values("day")
c1, c2 = st.columns(2)
with c1:
    fig = px.area(ph, x="day", y="tvl", color_discrete_sequence=[THEME], title="Pool TVL Over Time")
    fig.update_traces(line_color=THEME_EDGE)
    fig.update_layout(height=380, xaxis_title=None, xaxis_type="category", yaxis_title="TVL (USD)")
    show(fig)
with c2:
    fig = px.bar(ph, x="day", y="vol_24h", color_discrete_sequence=[THEME], title="Pool Daily Volume Over Time")
    fig.update_traces(marker_line_color=THEME_EDGE, marker_line_width=0.8)
    fig.update_layout(height=380, xaxis_title=None, xaxis_type="category", yaxis_title="Volume (USD)")
    show(fig)
c1, c2 = st.columns(2)
with c1:
    fig = px.bar(ph, x="day", y="fees_24h", color_discrete_sequence=[THEME], title="Pool Daily Fees Over Time")
    fig.update_traces(marker_line_color=THEME_EDGE, marker_line_width=0.8)
    fig.update_layout(height=380, xaxis_title=None, xaxis_type="category", yaxis_title="Fees (USD)")
    show(fig)
with c2:
    d = ph.assign(apr_24h=ph["apr_24h_bps"] / 100, apr_7d=ph["apr_7d_bps"] / 100).melt(
        id_vars="day", value_vars=["apr_24h", "apr_7d"], var_name="metric", value_name="pct")
    d["metric"] = d["metric"].map({"apr_24h": "APR 24h", "apr_7d": "APR 7d"})
    line_over_time(d, "pct", "Pool APR Over Time", color="metric", ytitle="APR (%)", height=380, ysuffix="%")

mk_tab = pd.DataFrame({h: {w: r[f"mk_{w}_{h}_apr_bps"] / 100 for w in mc.WINDOWS} for h in mc.HORIZONS})
mk_usd = pd.DataFrame({h: {w: r[f"mk_{w}_{h}_usd"] for w in mc.WINDOWS} for h in mc.HORIZONS})
c1, c2 = st.columns(2)
with c1:
    st.markdown("**Markout APR (%)** — rows: window, columns: horizon")
    st.dataframe(mk_tab.style.format("{:+.2f}%"), use_container_width=True)
with c2:
    st.markdown("**Markout P&L (USD)** — rows: window, columns: horizon")
    st.dataframe(mk_usd.style.format("${:,.2f}"), use_container_width=True)
if not q.empty and ((q["pool"] == r["pool"]) & (q["chain_id"] == r["chain_id"])).any():
    depth_chart(q[(q["pool"] == r["pool"]) & (q["chain_id"] == r["chain_id"])].iloc[0], r, f"Depth Curve — {r['pair']}")
with st.expander("All fields for this pool"):
    st.dataframe(r.drop(labels=["reason_list"]).astype(str).rename("value").to_frame(), use_container_width=True)

st.divider()

# ═════════════════════════════ All Pools ═════════════════════════════
st.header("All Pools")
show_t = p.sort_values("tvl", ascending=False).rename(columns={
    "logo0": "Token0", "logo1": "Token1", "chain": "Chain", "pair": "Pair", "pool": "Pool", "tier": "Tier", "tvl": "TVL (USD)",
    "vol_24h": "Volume 24h (USD)", "vol_7d": "Volume 7d (USD)", "vol_30d": "Volume 30d (USD)", "vol_all": "All-Time Volume (USD)",
    "fees_24h": "Fees 24h (USD)", "swaps_24h": "Swaps 24h", "apr_24h_pct": "APR 24h %", "apr_7d_pct": "APR 7d %",
    "trading_pnl_apr_7d_pct": "Trading P&L APR 7d %", "turnover_24h": "Turnover 24h", "price0": "Token0 Price (USD)",
    "price1": "Token1 Price (USD)", "provider_status": "Price Provider", "provider_type": "Provider Type",
    "locked_pricing": "Locked Pricing", "paused": "Paused", "curator": "Curator", "verified_admin": "Verified",
    "created_date": "Created", "explorer_url": "Explorer"})[[
    "Token0", "Token1", "Chain", "Pair", "Pool", "Tier", "TVL (USD)", "Volume 24h (USD)", "Volume 7d (USD)", "Volume 30d (USD)",
    "All-Time Volume (USD)", "Fees 24h (USD)", "Swaps 24h", "APR 24h %", "APR 7d %", "Trading P&L APR 7d %", "Turnover 24h",
    "Token0 Price (USD)", "Token1 Price (USD)", "Price Provider", "Provider Type", "Locked Pricing", "Paused", "Curator",
    "Verified", "Created", "Explorer"]]
st.dataframe(
    show_t, use_container_width=True, hide_index=True,
    column_config={
        "Token0": st.column_config.ImageColumn("Token0", width="small"), "Token1": st.column_config.ImageColumn("Token1", width="small"),
        **{k_: st.column_config.NumberColumn(format="$%.0f") for k_ in ("TVL (USD)", "Volume 24h (USD)", "Volume 7d (USD)",
                                                                      "Volume 30d (USD)", "All-Time Volume (USD)")},
        "Fees 24h (USD)": st.column_config.NumberColumn(format="$%.2f"), "Swaps 24h": st.column_config.NumberColumn(format="%.0f"),
        "APR 24h %": st.column_config.NumberColumn(format="%.2f%%"), "APR 7d %": st.column_config.NumberColumn(format="%.2f%%"),
        "Trading P&L APR 7d %": st.column_config.NumberColumn(format="%.2f%%"), "Turnover 24h": st.column_config.NumberColumn(format="%.2fx"),
        "Token0 Price (USD)": st.column_config.NumberColumn(format="$%.4f"), "Token1 Price (USD)": st.column_config.NumberColumn(format="$%.4f"),
        "Created": st.column_config.DatetimeColumn(format="YYYY-MM-DD"),
        "Explorer": st.column_config.LinkColumn("Explorer", display_text="Open ↗"),
    },
)
dl1, dl2 = st.columns(2)
dl1.download_button("⬇️ Download pools table (CSV)", show_t.drop(columns=["Token0", "Token1"]).to_csv(index=False).encode("utf-8"),
                    file_name="metric_pools.csv", mime="text/csv")
dl2.download_button("⬇️ Download every API field (CSV)", p_all.drop(columns=["reason_list"]).to_csv(index=False).encode("utf-8"),
                    file_name="metric_pools_all_fields.csv", mime="text/csv")
with st.expander("Every field returned by the API (all pools, all columns)"):
    st.dataframe(p_all.drop(columns=["reason_list"]), use_container_width=True, hide_index=True)

# =========================================================
# METRIC GLOSSARY — RENDERED AT THE BOTTOM OF THE PAGE
# =========================================================
def render_metric_glossary():
    glossary_box = st.expander("Metric Glossary")
    glossary_box.markdown(
        """
        - **TVL:** Total value locked in a pool, in USD (`tvlFiat`). Pools below the *Min TVL* filter are hidden from charts (the API's own default floor is $10).
        - **Volume (24h / 7d / 30d / All-Time):** Swap volume in USD over each window, from the API's `volumeByWindow`. 24h comes from the pool's 24h analytics.
        - **Fees (24h):** Fees earned by the pool over the last 24h in USD. **Swaps** = number of swap transactions.
        - **Capital Turnover:** 24h volume ÷ TVL. Higher means each dollar of liquidity is working harder.
        - **LP APR (24h / 7d):** Annualised fee return for liquidity providers (`aprBps`, shown in %). The dashboard's headline APR is TVL-weighted.
        - **Trading P&L APR (7d):** Annualised result of LP trading (spread captured minus adverse selection), `tradingPnlAprBps7d`.
        - **Markout:** Compares each fill with the market price 1m / 5m / 30m later. Positive = LPs kept their edge. **Markout APR** is annualised on liquidity that actually traded and can be very large; read it with **Traded-Liquidity Share** and **Priced Volume Share**.
        - **Tier (green / yellow / red):** Metric's classification of a pool's safeguards and permissions for public LPs (not of its profitability). Green = anchored pricing + verified curator + immutable StopLoss; yellow = passes the baseline checks but one step short of green; red = any other configuration or a failed baseline check. **Reason codes** explain why a pool is not green.
        - **Price Provider:** The component that quotes a pool's price. Status: `healthy`, `feed_down`, `pool_refused`, `pool_paused`, `unknown`. **Anchored** providers follow external feeds; **regular** ones do not. **Locked pricing** means the provider cannot be swapped.
        - **Cooldown:** Time a pool must wait before its price provider can change; "never" means it cannot change.
        - **Curator (admin):** The account managing a pool and its curator fees. **Verified** curators are vetted by Metric.
        - **Protocol / Curator spread fee:** Share of the pool's spread paid to the protocol / curator (also notional fees, expressed as % of trade value).
        - **Extensions:** Optional safeguards. **Stop-loss** pauses quoting after a drawdown trigger and decays back at a set rate per day; **Price-velocity guard** limits how fast the quoted price may move per block.
        - **Token flows:** Per token over 24h — inflow (paid into pools), outflow (paid out) and net flow. Net > 0 means pools accumulated the token.
        - **Bid / Ask:** Pool prices including spread and fees, quoted as token1 per whole token0. **Spread (bps)** = (ask − bid) ÷ mid × 10,000. A pool without a healthy price provider has no usable quote.
        - **Depth (±x%):** USD size tradable before the marginal price moves by x% (bin edges, so conservative). **Tradable inventory** is the token balance available to trade against.
        - **Route simulator:** Live call to the routing API: direct, one-hop or split routes, with price impact. Not financial advice or a guaranteed execution price.
        - **Delisted pools:** Pools Metric has blacklisted; shown for completeness and excluded from KPIs.
        - **Over Time charts:** Built from daily snapshots of every pool, recorded at the end of each UTC day (`collect_daily_snapshot.py`). Until today is recorded, a live snapshot is used for today.
        - **Normalized (stacked) charts:** 100% stacked bars showing each group's share of the day's total.
        """
    )


st.markdown("---")

render_metric_glossary()

st.markdown(
    f"""
    <div style="background:linear-gradient(180deg,#f2fcfe 0%,#d3f3fb 100%); border:1.5px solid {ABOUT_COLOR};
                border-left:6px solid {ABOUT_COLOR}; border-radius:12px; padding:14px 18px; margin:18px 0 6px 0;
                color:#1a1a1a; font-size:15px; line-height:1.6;">
        <b>Support our work.</b> Maintaining this dashboard — keeping the data pipeline running, recording daily
        snapshots and building new analytics — takes continuous effort. If you find it valuable, we would greatly
        appreciate your support, whether financial, through feedback, or by sharing it with others. Every
        contribution helps us keep improving it. A donation address is provided below.
    </div>
    """,
    unsafe_allow_html=True,
)

st.markdown("")
st.markdown(
    f"""
    <!-- Support / Tips Box -->
    <div style="
        background-color: #f2fcfe;
        border-left: 5px solid {THEME};
        border: 1px solid {THEME};
        border-left: 5px solid {THEME};
        padding: 12px;
        border-radius: 10px;
        margin-top: 10px;
        font-size: 15px;
        color: #333;
    ">
        🎁 <b>Support / Tips:</b><br>
        <code>0x621bd661e3d57da1c8237209824827f1027abf62</code>
    </div>
    """,
    unsafe_allow_html=True
)

_gen = p_all["a_generated_ts"].max()
if pd.notna(_gen):
    st.caption(f"last_updated: {pd.to_datetime(_gen, unit='s').strftime('%Y-%m-%d %H:%M')} UTC")
