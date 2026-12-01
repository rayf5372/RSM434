"""Option strategies through market regimes: data, regime rules, metrics, stress windows, HMM overlay, playbook.

Shared by IP3_Regime_Study.ipynb and monitor.py. Inputs live in data/ next to this file:

    data/bloomberg/bbg_data.xlsx   the eight Cboe strategy indices, SPXT Index, LUACOAS Index (one sheet each)
    data/fred/<id>.csv             VIXCLS, DGS2, DGS5, DTB3, BAMLC0A0CM; refresh_fred() re-downloads them
"""

from __future__ import annotations

import os
import warnings
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
OUTPUT = ROOT / "output"
BLOOMBERG_FILE = DATA / "bloomberg" / "bbg_data.xlsx"
FRED_DIR = DATA / "fred"
FRED_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id={}"
FRED_SERIES = {
    "VIXCLS": "VIX close",
    "DGS2": "2-year Treasury yield (%)",
    "DGS5": "5-year Treasury yield (%)",
    "DTB3": "3-month T-bill rate (%)",
    "BAMLC0A0CM": "ICE BofA US Corporate IG OAS (%), FRED keeps about 3 years",
}

STRATEGIES = {
    "BXM": ("BuyWrite", "S&P 500", "Sells a 1-month at-the-money call", "Income", "Short"),
    "BXMD": ("30-Delta BuyWrite", "S&P 500", "Sells a 1-month 30-delta call", "Income", "Short"),
    "BXY": ("2% OTM BuyWrite", "S&P 500", "Sells a 1-month call 2% out of the money", "Income", "Short"),
    "PUT": ("PutWrite", "T-bills", "Sells a 1-month at-the-money put, fully collateralized", "Income", "Short"),
    "CNDR": ("Iron Condor", "T-bills", "Sells 20-delta put and call, buys 5-delta wings", "Range", "Short"),
    "BFLY": ("Iron Butterfly", "T-bills", "Sells at-the-money put and call, buys 5% OTM wings", "Range", "Short"),
    "CLL": ("95-110 Collar", "S&P 500", "Buys a quarterly 5% OTM put, sells a monthly 10% OTM call", "Protection", "Net long"),
    "PPUT": ("5% Put Protection", "S&P 500", "Buys a 1-month 5% OTM put", "Protection", "Long"),
}
BENCHMARK = "SPX_TR"
ASSETS = [*STRATEGIES, BENCHMARK]

# Aug 2008 is the first reading (CLL's history starts 26 Aug 2008), so Sep 2008 is the first measured return.
# The evidence stops at the Oct 2026 return so every figure matches the playbook; later month-ends are readings only.
FIRST_READING = pd.Period("2008-08", "M")
EVIDENCE_END = pd.Period("2026-10", "M")

# Both feeds carry this print; a T-bill-backed butterfly does not gain 6.8% and give it back the next day.
DATA_FIXES = [{"series": "BFLY", "date": "2022-05-31",
               "reason": "+6.8% then -5.9% the next day while the S&P 500 fell 0.6% and 0.7%"}]

VOL_REGIMES = ["Low/Falling", "Low/Rising", "High/Rising", "High/Falling"]
NICKNAMES = {"Low/Falling": "Calm", "Low/Rising": "Waking up", "High/Rising": "Stress", "High/Falling": "Recovery"}
REGIME_COLORS = {"Low/Falling": "#1f7a4d", "Low/Rising": "#8a6a12", "High/Rising": "#9b2c2c", "High/Falling": "#1d4e89"}
STRATEGY_COLORS = {
    "BXM": "#1F4E79", "BXMD": "#5B8FB8", "BXY": "#8FB8D6", "PUT": "#E09F3E", "CNDR": "#6B4C9A",
    "BFLY": "#C48AD4", "CLL": "#C4504A", "PPUT": "#7A2420", "SPX_TR": "#1C1915",
}

EPISODES = [
    {"id": "gfc", "name": "Financial crisis", "start": "2008-09-15", "end": "2009-03-09"},
    {"id": "volmageddon", "name": "Volmageddon", "start": "2018-01-26", "end": "2018-02-08"},
    {"id": "covid", "name": "COVID crash", "start": "2020-02-19", "end": "2020-03-23"},
    {"id": "bear_2022", "name": "2022 bear market", "start": "2022-01-03", "end": "2022-10-12"},
]

HMM_STATES = ("Calm", "Transition", "Stress")
HMM_FEATURES = ("log_vix", "vix_change_1m", "credit_change_3m_bp")
HMM_SEED, HMM_RESTARTS = 434, 10
VAR_MIN_MONTHS = 20  # a 95% VaR from fewer months rests on one or two observations

# Rows of the playbook deck. `call` is the action and `trigger` what would change it; `tag` is the two-word form.
# `lead` is the series whose Sharpe against the S&P sets the confidence rule (for the false alarm the verdict is
# that PPUT trails the S&P); SPX_TR means "the S&P beats every strategy". The credit row is a modifier inside
# Calm, judged by hand.
PLAYBOOK = pd.DataFrame([
    ("Calm", "Low/Falling", "PUT, then BXY, BXM, BXMD", "CLL, PPUT, BFLY",
     "Sell premium: PUT, then buy-writes.", "Credit starts widening → step back", "sell premium", "PUT"),
    ("Calm, credit widening", "Low/Falling with credit widening", "Step back from the Calm book", "BXM, BXMD, BXY",
     "Step back: cut the buy-writes.", "Credit tightens → sell premium again", "step back", None),
    ("Waking up", "Low/Rising", "Stay close to the benchmark; BXMD or PPUT", "CNDR, BFLY",
     "Stay near the S&P: BXMD or PPUT.", "Stress confirmed → buy PPUT", "stay near S&P", "SPX_TR"),
    ("Stress, confirmed", "High/Rising, HMM Transition or Stress", "PPUT; CLL to cap the worst month",
     "Buy-writes, PUT, CNDR, BFLY", "Buy PPUT. Cut short-vol income.", "HMM back to Calm → hold the S&P",
     "buy PPUT", "PPUT"),
    ("Stress, false alarm", "High/Rising, HMM Calm", "Stay close to the benchmark", "Paying for PPUT; CNDR, BFLY",
     "Hold the S&P. PPUT on standby.", "HMM leaves Calm → buy PPUT", "hold S&P", "PPUT"),
    ("Recovery", "High/Falling", "CLL (most consistent)", "BFLY",
     "Stay near the S&P. CLL is steadiest.", "VIX below its median → sell premium", "stay near S&P", "CLL"),
], columns=["row", "reading", "favour", "avoid", "call", "trigger", "tag", "lead"]).set_index("row")
MAIN_ROWS = [r for r in PLAYBOOK.index if r != "Calm, credit widening"]


# ---------------------------------------------------------------- data

def refresh_fred() -> pd.Series:
    """Re-download the FRED series into data/fred (no API key needed). Returns the last date in each."""
    import requests

    for sid in FRED_SERIES:
        resp = requests.get(FRED_URL.format(sid), timeout=30)
        resp.raise_for_status()
        if not resp.content.lstrip().startswith(b"observation_date"):
            raise ValueError(f"FRED did not return a CSV for {sid}")
        (FRED_DIR / f"{sid}.csv").write_bytes(resp.content)
    return pd.Series({sid: _read_fred(sid).index.max().date() for sid in FRED_SERIES}, name="last date")


def _read_fred(sid: str) -> pd.Series:
    df = pd.read_csv(FRED_DIR / f"{sid}.csv")
    values = pd.to_numeric(df.iloc[:, 1], errors="coerce").to_numpy()
    return pd.Series(values, index=pd.to_datetime(df.iloc[:, 0]), name=sid).dropna().sort_index()


def _read_bloomberg(book: pd.ExcelFile, sheet: str) -> pd.Series:
    df = book.parse(sheet, header=None)
    first = df.iloc[:, 0]
    # Cells without a date format come through as Excel day counts.
    serial = first.map(lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and 20000 <= v <= 80000)
    if serial.any():
        days = pd.to_numeric(first.where(serial), errors="coerce")
        first = first.where(~serial, pd.to_datetime(days, unit="D", origin="1899-12-30"))
    dates = pd.to_datetime(first, errors="coerce", format="mixed")
    values = pd.to_numeric(df.iloc[:, 1], errors="coerce")
    s = pd.Series(values.to_numpy(), index=pd.DatetimeIndex(dates)).loc[lambda x: x.index.notna()].dropna()
    s = s[~s.index.duplicated(keep="last")].sort_index()
    return s[s.index < pd.Timestamp.today().normalize()]  # an intraday pull includes a live value for today


def load_daily() -> tuple[pd.DataFrame, dict]:
    """Daily table of the strategies, S&P 500 TR, FRED series and the credit spread used by the rules (CREDIT_BP).

    CREDIT_BP is Bloomberg's LUACOAS. After its last date it is carried forward with the daily change in
    ICE BofA's IG OAS from FRED, so a 3-month change never mixes the two levels."""
    book = pd.ExcelFile(BLOOMBERG_FILE)
    cols = {sym: _read_bloomberg(book, sym) for sym in STRATEGIES}
    cols[BENCHMARK] = _read_bloomberg(book, "SPXT")
    oas = _read_bloomberg(book, "IG_OAS")
    oas = oas * 100 if oas.median() < 20 else oas  # exports come in % or bp
    cols.update({sid: _read_fred(sid) for sid in FRED_SERIES})
    daily = pd.DataFrame(cols).sort_index()
    daily.index.name = "date"

    ice = daily["BAMLC0A0CM"].dropna() * 100
    last_bbg = oas.index.max()
    anchor = ice.loc[:last_bbg].iloc[-1]
    after = ice.loc[ice.index > last_bbg]
    daily["CREDIT_BP"] = pd.concat([oas, oas.iloc[-1] + (after - anchor)])
    daily["ICE_OAS_BP"] = ice

    for fix in DATA_FIXES:
        daily.loc[pd.Timestamp(fix["date"]), fix["series"]] = np.nan
    info = {
        "bloomberg_last": last_bbg,
        "credit_extended_to": after.index.max() if len(after) else None,
        "vix_last": daily["VIXCLS"].dropna().index.max(),
    }
    return daily, info


def coverage(daily: pd.DataFrame) -> pd.DataFrame:
    """First and last date of every input series."""
    cols = [*ASSETS, *FRED_SERIES, "CREDIT_BP"]
    return pd.DataFrame({
        "first": [daily[c].dropna().index.min().date() for c in cols],
        "last": [daily[c].dropna().index.max().date() for c in cols],
    }, index=cols)


def month_end_calendar(daily: pd.DataFrame) -> pd.DatetimeIndex:
    """Last VIX session of every complete month. A month counts only once the data reaches its last trading
    day, which is never more than 4 calendar days before the month's last day."""
    days = daily["VIXCLS"].dropna().index
    last = pd.Series(days, index=days).groupby(days.to_period("M")).max()
    gap = (last.index.to_timestamp(how="end").normalize() - pd.DatetimeIndex(last.to_numpy())).days
    return pd.DatetimeIndex(last[gap <= 4].to_numpy(), name="month_end")


def last_on_or_before(frame: pd.DataFrame, dates: pd.DatetimeIndex) -> pd.DataFrame:
    """Each column's last observation on or before each date."""
    return pd.DataFrame({c: frame[c].dropna().reindex(dates, method="ffill") for c in frame}, index=dates)


# ---------------------------------------------------------------- regime rules

def _flag(x: pd.Series, yes: str, no: str) -> pd.Series:
    """`yes` where x > 0, `no` where x <= 0 (a tie counts as `no`), missing where x is missing."""
    return pd.Series(np.where(x > 0, yes, no), index=x.index).where(x.notna())


def compute_signals(daily: pd.DataFrame, dates: pd.DatetimeIndex) -> pd.DataFrame:
    """The regime reading at each date in `dates`, using only data dated on or before it. Changes are measured
    against the previous date in `dates` (1 month) and three dates back (3 months)."""
    vix = daily["VIXCLS"].dropna()
    yields = daily[["DGS2", "DGS5"]].dropna()
    inputs = pd.DataFrame({
        "vix": vix,
        "vix_median_12m": vix.rolling("365D").median(),
        "credit_bp": daily["CREDIT_BP"],
        "dgs2": yields["DGS2"],
        "dgs5": yields["DGS5"],
    })
    sig = last_on_or_before(inputs, dates)
    sig["slope_2s5s_bp"] = (sig["dgs5"] - sig["dgs2"]) * 100
    sig["vix_change_1m"] = sig["vix"].diff()
    sig["credit_change_3m_bp"] = sig["credit_bp"].diff(3)
    sig["slope_change_3m_bp"] = sig["slope_2s5s_bp"].diff(3)
    sig["vol_regime"] = (_flag(sig["vix"] - sig["vix_median_12m"], "High", "Low") + "/"
                         + _flag(sig["vix_change_1m"], "Rising", "Falling"))
    sig["regime"] = sig["vol_regime"].map(NICKNAMES)
    sig["credit_signal"] = _flag(sig["credit_change_3m_bp"], "Widening", "Tightening")
    sig["slope_signal"] = _flag(sig["slope_change_3m_bp"], "Steepening", "Flattening")
    return sig


def reading_at(daily: pd.DataFrame, when, month_ends: pd.DatetimeIndex) -> pd.Series:
    """The same rules on any date: the 1-month change is against the previous month-end."""
    when = pd.Timestamp(when)
    dates = month_ends[month_ends < when].union(pd.DatetimeIndex([when]))
    return compute_signals(daily, dates).loc[when]


def lookahead_check(daily: pd.DataFrame, month_ends: pd.DatetimeIndex, readings: pd.DataFrame) -> pd.DataFrame:
    """Rebuild every reading from data cut off at its own date. Any row returned is a rule that used later data."""
    fields = ["vix", "vix_median_12m", "vix_change_1m", "credit_change_3m_bp", "slope_change_3m_bp",
              "vol_regime", "credit_signal"]
    bad = []
    for t in readings.index:
        redo = compute_signals(daily.loc[:t], month_ends[month_ends <= t]).loc[t]
        for f in fields:
            a, b = readings.at[t, f], redo[f]
            same = (pd.isna(a) and pd.isna(b)) or (a == b if isinstance(a, str) else bool(np.isclose(a, b)))
            if not same:
                bad.append({"month_end": t, "field": f, "full_sample": a, "cut_off": b})
    return pd.DataFrame(bad)


def monthly_panel(daily: pd.DataFrame, signals: pd.DataFrame) -> pd.DataFrame:
    """One row per return month in the evidence window: returns, the T-bill return (rate known at the start of
    the month / 12), and the reading at the previous month-end (`signal_date`)."""
    levels = last_on_or_before(daily[[*ASSETS, "DTB3"]], signals.index)
    returns = levels[ASSETS] / levels[ASSETS].shift(1) - 1
    returns["RF"] = levels["DTB3"].shift(1) / 100 / 12
    prior = signals.shift(1)
    prior.insert(0, "signal_date", signals.index.to_series().shift(1))
    panel = returns.join(prior)
    months = panel.index.to_period("M")
    panel = panel[(months > FIRST_READING) & (months <= EVIDENCE_END)]
    if not (panel.index.to_period("M") - 1 == panel["signal_date"].dt.to_period("M")).all():
        raise AssertionError("a return month is paired with a reading other than the previous month-end")
    return panel


def halves(index: pd.DatetimeIndex) -> pd.Series:
    """'First half' / 'Second half' with equal numbers of months."""
    first = np.arange(len(index)) < (len(index) + 1) // 2
    return pd.Series(np.where(first, "First half", "Second half"), index=index)


def regime_counts(panel: pd.DataFrame, labels, order: list[str]) -> pd.DataFrame:
    labels = panel[labels] if isinstance(labels, str) else labels
    table = pd.crosstab(labels, halves(panel.index)).reindex(index=order, fill_value=0)
    table["All"] = table.sum(axis=1)
    table["Share"] = table["All"] / table["All"].sum()
    return table.rename_axis(index=None, columns=None)


# ---------------------------------------------------------------- metrics

METRICS = ["n", "ann_return", "ann_vol", "sharpe", "max_drawdown", "var_95", "cvar_95", "worst_return",
           "worst_month", "beta"]


def _metrics(r: pd.Series, rf: pd.Series, market: pd.Series) -> dict:
    a = pd.concat({"r": r, "rf": rf, "m": market}, axis=1).dropna()
    n = len(a)
    out = {k: np.nan for k in METRICS} | {"n": n, "worst_month": pd.NaT}
    if n < 2:
        return out
    r, m = a["r"], a["m"]
    sd = r.std(ddof=1)
    wealth = np.cumprod(np.r_[1.0, 1.0 + r.to_numpy()])
    q = r.quantile(0.05)
    out.update(
        ann_return=float(np.expm1(np.log1p(r).sum() * 12 / n)),
        ann_vol=sd * np.sqrt(12),
        sharpe=(r - a["rf"]).mean() / sd * np.sqrt(12) if sd > 0 else np.nan,
        max_drawdown=float((wealth / np.maximum.accumulate(wealth) - 1).min()),
        var_95=-q,
        cvar_95=-r[r <= q + 1e-12].mean(),
        worst_return=r.min(),
        worst_month=r.idxmin(),
        beta=1.0 if np.allclose(r, m) else r.cov(m) / m.var(ddof=1),
    )
    return out


def performance_table(panel: pd.DataFrame, labels=None, order: list[str] | None = None) -> pd.DataFrame:
    """One row per (group, series). `labels` is a column name or a Series aligned with the panel; None = all months."""
    if labels is None:
        groups = [("All", panel)]
    else:
        labels = panel[labels] if isinstance(labels, str) else labels.reindex(panel.index)
        order = order or list(pd.unique(labels.dropna()))
        groups = [(g, panel[labels == g]) for g in order if (labels == g).any()]
    rows = [{"group": g, "asset": a, **_metrics(f[a], f["RF"], f[BENCHMARK])} for g, f in groups for a in ASSETS]
    return pd.DataFrame(rows)


def pivot(table: pd.DataFrame, metric: str, order: list[str] | None = None) -> pd.DataFrame:
    """Series down, groups across."""
    out = table.pivot(index="asset", columns="group", values=metric).reindex(ASSETS)
    return out[[c for c in (order or out.columns) if c in out.columns]]


def stability_table(panel: pd.DataFrame, labels, order: list[str]) -> pd.DataFrame:
    """Sharpe and return in each half of the sample, inside each group, with sign and rank flips.
    Rank 1 is the highest Sharpe among the eight strategies and the S&P in that group and half."""
    labels = panel[labels] if isinstance(labels, str) else labels.reindex(panel.index)
    half = halves(panel.index)
    rows = []
    for g in order:
        sides = {}
        for h in ("First half", "Second half"):
            side = performance_table(panel[(labels == g) & (half == h)]).set_index("asset")
            side["rank"] = side["sharpe"].rank(ascending=False, method="min")
            sides[h] = side
        a, b = sides["First half"], sides["Second half"]
        for asset in ASSETS:
            rows.append({
                "group": g, "asset": asset, "n_first": int(a.at[asset, "n"]), "n_second": int(b.at[asset, "n"]),
                "sharpe_first": a.at[asset, "sharpe"], "sharpe_second": b.at[asset, "sharpe"],
                "rank_first": a.at[asset, "rank"], "rank_second": b.at[asset, "rank"],
                "sign_flip": bool(np.sign(a.at[asset, "sharpe"]) != np.sign(b.at[asset, "sharpe"])),
            })
    return pd.DataFrame(rows)


# ---------------------------------------------------------------- stress windows

def run_episodes(daily: pd.DataFrame, month_ends: pd.DatetimeIndex, readings: pd.DataFrame):
    """For each window: total return and drawdown per series, wealth paths rebased to 100, and the readings
    before it (last month-end strictly before the start, and the same rules on the last session before it)."""
    stats, paths, context = [], {}, []
    vix_days = daily["VIXCLS"].dropna().index
    for ep in EPISODES:
        start, end = pd.Timestamp(ep["start"]), pd.Timestamp(ep["end"])
        px = daily.loc[start:end, ASSETS]
        paths[ep["name"]] = px.apply(lambda s: s / s.dropna().iloc[0] * 100)
        for asset in ASSETS:
            s = px[asset].dropna()
            stats.append({"episode": ep["name"], "asset": asset, "total_return": s.iloc[-1] / s.iloc[0] - 1,
                          "max_drawdown": (s / s.cummax() - 1).min()})
        prior_dt = readings.index[readings.index < start][-1]
        eve = vix_days[vix_days < start][-1]
        prior, eve_r = readings.loc[prior_dt], reading_at(daily, eve, month_ends)
        vix = daily["VIXCLS"].loc[start:end]
        context.append({
            "episode": ep["name"], "window": f"{start:%d %b %Y} to {end:%d %b %Y}",
            "prior_month_end": prior_dt.date(), "prior_vix": prior["vix"], "prior_median": prior["vix_median_12m"],
            "prior_regime": prior["vol_regime"], "prior_credit": prior["credit_signal"],
            "prior_credit_change_bp": prior["credit_change_3m_bp"],
            "eve": eve.date(), "eve_vix": eve_r["vix"], "eve_regime": eve_r["vol_regime"],
            "eve_credit": eve_r["credit_signal"], "vix_peak": vix.max(), "vix_peak_date": vix.idxmax().date(),
        })
    return pd.DataFrame(stats), paths, pd.DataFrame(context).set_index("episode")


# ---------------------------------------------------------------- hidden Markov model

def _logsumexp(x: np.ndarray, axis: int) -> np.ndarray:
    top = np.max(x, axis=axis, keepdims=True)
    return np.squeeze(top + np.log(np.sum(np.exp(x - top), axis=axis, keepdims=True)), axis=axis)


def _gaussian_logpdf(x: np.ndarray, mean: np.ndarray, cov: np.ndarray) -> np.ndarray:
    _, logdet = np.linalg.slogdet(cov)
    d = x - mean
    return -0.5 * (x.shape[1] * np.log(2 * np.pi) + logdet + np.einsum("ti,ij,tj->t", d, np.linalg.inv(cov), d))


def _hmm_features(readings: pd.DataFrame) -> pd.DataFrame:
    frame = readings[["vix", "vix_change_1m", "credit_change_3m_bp"]].dropna().astype(float)
    frame["log_vix"] = np.log(frame["vix"])
    return frame[list(HMM_FEATURES)]


def _fit_one(features: np.ndarray, restarts: int, seed: int):
    import logging

    os.environ.setdefault("LOKY_MAX_CPU_COUNT", "1")
    warnings.filterwarnings("ignore", module="hmmlearn")
    logging.getLogger("hmmlearn").setLevel(logging.ERROR)  # EM wobbles of ~1e-3 at the tolerance are logged as warnings
    from hmmlearn.hmm import GaussianHMM

    best, best_score = None, -np.inf
    for k in range(restarts):
        model = GaussianHMM(n_components=3, covariance_type="full", n_iter=200, tol=1e-4,
                            random_state=seed + k, min_covar=1e-3)
        model.fit(features)
        score = model.score(features)
        if score > best_score:
            best, best_score = model, score
    order = np.argsort(best.means_[:, 0])  # Calm, Transition, Stress by mean log VIX
    best.startprob_ = best.startprob_[order]
    best.transmat_ = best.transmat_[np.ix_(order, order)]
    best.means_, best.covars_ = best.means_[order], best.covars_[order]
    return best, best_score


def filtered_probs(model, features: np.ndarray) -> np.ndarray:
    """P(state at t | observations through t): the forward filter, which never uses later months."""
    log_emit = np.column_stack([_gaussian_logpdf(features, model.means_[k], model.covars_[k]) for k in range(3)])
    log_trans = np.log(np.clip(model.transmat_, 1e-300, None))
    alpha = np.empty_like(log_emit)
    alpha[0] = np.log(np.clip(model.startprob_, 1e-300, None)) + log_emit[0]
    for t in range(1, len(alpha)):
        alpha[t] = log_emit[t] + _logsumexp(alpha[t - 1][:, None] + log_trans, axis=0)
    return np.exp(alpha - _logsumexp(alpha, axis=1)[:, None])


def fit_hmm(evidence_readings: pd.DataFrame, restarts: int = HMM_RESTARTS, seed: int = HMM_SEED) -> dict:
    """3-state Gaussian HMM on log VIX, the 1-month VIX change and the 3-month credit change, fitted on the
    evidence window and standardized with its mean and standard deviation. Parameters are then frozen."""
    raw = _hmm_features(evidence_readings)
    mu, sd = raw.mean().to_numpy(), raw.std(ddof=0).to_numpy()
    model, score = _fit_one(((raw - mu) / sd).to_numpy(), restarts, seed)
    return {"model": model, "mu": mu, "sd": sd, "score": score, "start": raw.index[0]}


def hmm_states(hmm: dict, readings: pd.DataFrame) -> pd.DataFrame:
    """Filtered probabilities and the most likely state at each month-end from the fit's first month onward,
    including month-ends after the evidence window (frozen parameters, filter run forward)."""
    raw = _hmm_features(readings.loc[hmm["start"]:])
    probs = filtered_probs(hmm["model"], ((raw - hmm["mu"]) / hmm["sd"]).to_numpy())
    out = pd.DataFrame(probs, index=raw.index, columns=[f"p_{s}" for s in HMM_STATES])
    out["hmm_state"] = [HMM_STATES[k] for k in probs.argmax(axis=1)]
    return out


def hmm_next_month(hmm: dict, readings: pd.DataFrame, vix_grid=None) -> pd.DataFrame:
    """Filtered probabilities at the next month-end for each possible VIX close, holding the 3-month credit
    change at its latest value. The first row that is not Calm is the VIX level that would confirm Stress."""
    vix_grid = np.round(np.arange(10.0, 60.01, 0.05), 2) if vix_grid is None else np.asarray(vix_grid, float)
    raw = _hmm_features(readings.loc[hmm["start"]:])
    model = hmm["model"]
    prior = filtered_probs(model, ((raw - hmm["mu"]) / hmm["sd"]).to_numpy())[-1] @ model.transmat_
    vix_now, credit = raw.index[-1], readings["credit_change_3m_bp"].iloc[-1]
    feats = np.column_stack([np.log(vix_grid), vix_grid - readings.at[vix_now, "vix"], np.full_like(vix_grid, credit)])
    z = (feats - hmm["mu"]) / hmm["sd"]
    log_post = np.log(np.clip(prior, 1e-300, None)) + np.column_stack(
        [_gaussian_logpdf(z, model.means_[k], model.covars_[k]) for k in range(3)])
    probs = np.exp(log_post - _logsumexp(log_post, axis=1)[:, None])
    out = pd.DataFrame(probs, index=pd.Index(vix_grid, name="vix"), columns=[f"p_{s}" for s in HMM_STATES])
    out["hmm_state"] = [HMM_STATES[k] for k in probs.argmax(axis=1)]
    return out


def realtime_hmm(evidence_readings: pd.DataFrame, first: int = 48, restarts: int = 4) -> pd.Series:
    """Refit at every month-end from the 49th on, using and standardizing only the data up to that date.
    Returns the filtered state on each date. About 170 fits, so it takes a minute or two."""
    raw_all = _hmm_features(evidence_readings)
    out = {}
    for t in range(first, len(raw_all)):
        raw = raw_all.iloc[:t + 1]
        mu, sd = raw.mean().to_numpy(), raw.std(ddof=0).to_numpy()
        features = ((raw - mu) / sd).to_numpy()
        model, _ = _fit_one(features, restarts, HMM_SEED)
        out[raw.index[-1]] = HMM_STATES[int(filtered_probs(model, features)[-1].argmax())]
    return pd.Series(out, name="hmm_realtime")


# ---------------------------------------------------------------- playbook

def playbook_row(vol_regime: str, credit_signal: str, hmm_state: str | None) -> str:
    """The playbook row a reading falls in. Calm with widening credit is the modifier row."""
    if vol_regime == "Low/Falling":
        return "Calm, credit widening" if credit_signal == "Widening" else "Calm"
    if vol_regime == "High/Rising":
        return "Stress, false alarm" if hmm_state == "Calm" else "Stress, confirmed"
    return NICKNAMES[vol_regime]


def playbook_labels(panel: pd.DataFrame, states: pd.Series) -> pd.Series:
    """Main playbook row for every return month, from the reading and the HMM state at its signal date."""
    hmm = panel["signal_date"].map(states)
    rows = [playbook_row(v, "Tightening", h) for v, h in zip(panel["vol_regime"], hmm)]
    return pd.Series(rows, index=panel.index, name="playbook_row")


def playbook_evidence(panel: pd.DataFrame, labels: pd.Series) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Metrics and half-sample Sharpes for each playbook row (the credit modifier included), plus the
    confidence rule: High if the lead's verdict against the S&P holds in both halves with 30+ months in each,
    Medium if it holds with fewer, Low if it flips or the row has under 15 months."""
    calm_wide = (panel["vol_regime"] == "Low/Falling") & (panel["credit_signal"] == "Widening")
    frames = [(r, labels == r) for r in MAIN_ROWS] + [("Calm, credit widening", calm_wide)]
    metrics, stab = [], []
    for row, mask in frames:
        sub = panel[mask]
        metrics.append(performance_table(sub).assign(group=row))
        stab.append(stability_table(panel.assign(_g=np.where(mask, row, None)), "_g", [row]))
    metrics, stab = pd.concat(metrics, ignore_index=True), pd.concat(stab, ignore_index=True)

    verdicts = []
    for row in PLAYBOOK.index:
        s = stab[stab["group"] == row].set_index("asset")
        n1, n2 = int(s["n_first"].iloc[0]), int(s["n_second"].iloc[0])
        lead = PLAYBOOK.at[row, "lead"]
        if lead is None:
            holds, conf = None, "Low"
        else:
            if lead == BENCHMARK:
                holds = bool((s.loc[BENCHMARK, ["rank_first", "rank_second"]] == 1).all())
            else:
                gap = s.loc[lead, ["sharpe_first", "sharpe_second"]] - s.loc[BENCHMARK, ["sharpe_first", "sharpe_second"]].to_numpy()
                holds = bool(np.sign(gap.iloc[0]) == np.sign(gap.iloc[1]))
            conf = "Low" if (not holds or n1 + n2 < 15) else ("High" if min(n1, n2) >= 30 else "Medium")
        verdicts.append({"row": row, "months": n1 + n2, "first_half": n1, "second_half": n2,
                         "holds_both_halves": holds, "confidence": conf})
    return metrics, stab.merge(pd.DataFrame(verdicts), left_on="group", right_on="row").drop(columns="row")


def playbook_table(metrics: pd.DataFrame, stability: pd.DataFrame) -> pd.DataFrame:
    """The deck's calls next to the recomputed evidence: the lead series against the S&P, overall and by half."""
    out = []
    for row in PLAYBOOK.index:
        m = metrics[metrics["group"] == row].set_index("asset")
        s = stability[stability["group"] == row].set_index("asset")
        v, lead = s.iloc[0], PLAYBOOK.at[row, "lead"]
        n, spx, cvar = int(v["months"]), m.at[BENCHMARK, "sharpe"], m.at[BENCHMARK, "cvar_95"]
        h1, h2 = s.at[BENCHMARK, "sharpe_first"], s.at[BENCHMARK, "sharpe_second"]
        if lead is None:
            bw = m.loc[["BXM", "BXMD", "BXY"], "sharpe"]
            check = f"S&P {spx:.2f}; buy-writes {bw.min():.2f} to {bw.max():.2f}"
            by_half = f"S&P {h1:.2f} / {h2:.2f}"
            text = (f"S&P Sharpe {spx:.2f} over {n} months ({h1:.2f} in 2008-17, {h2:.2f} in 2017-26); "
                    f"buy-writes {bw.min():.2f} to {bw.max():.2f}. Thin, and most of the loss is in the first half.")
        elif lead == BENCHMARK:
            r1, r2 = int(s.at[BENCHMARK, "rank_first"]), int(s.at[BENCHMARK, "rank_second"])
            check = f"S&P {spx:.2f}, best of the nine series"
            by_half = f"S&P rank {r1} / {r2}"
            text = (f"S&P Sharpe {spx:.2f} over {n} months, the best of the nine series"
                    f"{' in both halves' if v['holds_both_halves'] else ''}. S&P 95% CVaR {cvar:.1%}.")
        else:
            a, a1, a2 = m.at[lead, "sharpe"], s.at[lead, "sharpe_first"], s.at[lead, "sharpe_second"]
            check = f"{lead} {a:.2f} vs S&P {spx:.2f}"
            by_half = f"{lead} {a1:.2f} / {a2:.2f} vs S&P {h1:.2f} / {h2:.2f}"
            side = "ahead of" if a > spx else "behind"
            halves_txt = ("in both halves" if v["holds_both_halves"]
                          else f"but not in both halves ({a1:.2f} vs {h1:.2f}, then {a2:.2f} vs {h2:.2f})")
            text = f"{lead} Sharpe {a:.2f} vs S&P {spx:.2f} over {n} months, {side} the S&P {halves_txt}. S&P 95% CVaR {cvar:.1%}."
        out.append({
            "row": row, "reading": PLAYBOOK.at[row, "reading"], "months": n,
            "months_by_half": f"{int(v['first_half'])} / {int(v['second_half'])}",
            "favour": PLAYBOOK.at[row, "favour"], "avoid": PLAYBOOK.at[row, "avoid"], "call": PLAYBOOK.at[row, "call"],
            "trigger": PLAYBOOK.at[row, "trigger"],
            "sharpe_check": check, "by_half": by_half, "spx_cvar": cvar, "confidence": v["confidence"], "evidence": text,
        })
    return pd.DataFrame(out).set_index("row")


def next_month_scenarios(hmm: dict, readings: pd.DataFrame) -> pd.DataFrame:
    """The playbook row the next month-end would give for each band of VIX closes. The 12-month median and the
    3-month credit change are held at today's values, so the bands are approximate."""
    now = readings.iloc[-1]
    vix, med = float(now["vix"]), float(now["vix_median_12m"])
    nxt = hmm_next_month(hmm, readings)
    grid = np.unique(np.r_[nxt.index.to_numpy(), vix, vix + 1e-6, med, med + 1e-6])
    grid = grid[(grid >= nxt.index[0]) & (grid <= nxt.index[-1])]
    state = nxt["hmm_state"].reindex(grid, method="ffill").to_numpy()
    vol = [("High" if g > med else "Low") + "/" + ("Rising" if g > vix else "Falling") for g in grid]
    rows = [playbook_row(v, now["credit_signal"], s) for v, s in zip(vol, state)]
    frame = pd.DataFrame({"vix": grid, "vol_regime": vol, "hmm_state": state, "row": rows})
    starts = frame.index[frame["row"] != frame["row"].shift()]
    bands = []
    for i, k in enumerate(starts):
        end = frame.loc[starts[i + 1] - 1] if i + 1 < len(starts) else None
        bands.append({"vix_from": None if i == 0 else round(frame.at[k, "vix"], 2),
                      "vix_to": None if end is None else round(end["vix"], 2),
                      "reading": frame.at[k, "vol_regime"], "row": frame.at[k, "row"]})
    return pd.DataFrame(bands)


def scenario_text(bands: pd.DataFrame) -> str:
    """One line per band, e.g. 'VIX > 21.96: Stress, confirmed → buy PPUT'."""
    lines = []
    for b in bands.itertuples():
        if pd.isna(b.vix_from):
            where = f"≤ {b.vix_to:.2f}"
        elif pd.isna(b.vix_to):
            where = f"> {b.vix_from:.2f}"
        else:
            where = f"{b.vix_from:.2f}–{b.vix_to:.2f}"
        lines.append(f"VIX {where}: {b.row} → {PLAYBOOK.at[b.row, 'tag']}")
    return "\n".join(lines)


# ---------------------------------------------------------------- tables

LABELS = {
    "n": "Months", "ann_return": "Ann. return", "ann_vol": "Ann. vol", "sharpe": "Sharpe",
    "max_drawdown": "Max drawdown", "var_95": "95% VaR", "cvar_95": "95% CVaR", "worst_return": "Worst month",
    "worst_month": "Worst month date", "beta": "Beta",
}


def write_data_workbook(path: Path, sheets: dict[str, pd.DataFrame], notes: list[str]) -> Path:
    """The data, rules and metrics as one Excel file: a notes sheet, then one sheet per table."""
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    pct_cols = {"ann_return", "ann_vol", "max_drawdown", "var_95", "cvar_95", "worst_return", "total_return", "RF",
                *ASSETS, "spx_cvar"}
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with pd.ExcelWriter(path, engine="openpyxl") as xl:
        pd.DataFrame({"Notes": notes}).to_excel(xl, sheet_name="Read me", index=False)
        for name, frame in sheets.items():
            frame.to_excel(xl, sheet_name=name[:31])
        for ws in xl.book.worksheets:
            ws.freeze_panes = "B2"
            for cell in ws[1]:
                cell.font = Font(bold=True, color="FFFFFF")
                cell.fill = PatternFill("solid", fgColor="4A453F")
                cell.alignment = Alignment(wrap_text=True, vertical="center")
            for j, cell in enumerate(ws[1], start=1):
                header = str(cell.value or "")
                width = 12 if ws.title != "Read me" else 150
                ws.column_dimensions[get_column_letter(j)].width = max(width, min(len(header) + 2, 28))
                fmt = ("0.00%" if header in pct_cols else "0.00" if header in {"sharpe", "beta"} or "sharpe" in header
                       else None)
                for row in ws.iter_rows(min_row=2, min_col=j, max_col=j):
                    c = row[0]
                    if hasattr(c.value, "year"):
                        c.number_format = "yyyy-mm-dd"
                    elif fmt and isinstance(c.value, (int, float)):
                        c.number_format = fmt
            if ws.title == "Read me":
                for row in ws.iter_rows(min_row=2):
                    row[0].alignment = Alignment(wrap_text=True, vertical="top")
    return path


def fmt_metrics(table: pd.DataFrame):
    """Styled metrics table: returns and losses in %, Sharpe and beta to 2 decimals."""
    out = table.rename(columns=LABELS)
    pct = ["Ann. return", "Ann. vol", "Max drawdown", "95% VaR", "95% CVaR", "Worst month"]
    fmt = {c: "{:.1%}" for c in pct if c in out} | {"Sharpe": "{:.2f}", "Beta": "{:.2f}", "Months": "{:.0f}"}
    if "Worst month date" in out:
        fmt["Worst month date"] = lambda d: "" if pd.isna(d) else f"{pd.Timestamp(d):%b %Y}"
    return out.style.format(fmt, na_rep="-")


# ---------------------------------------------------------------- charts

def plot_timeline(daily: pd.DataFrame, readings: pd.DataFrame, states: pd.DataFrame | None = None):
    import matplotlib.pyplot as plt
    from matplotlib.patches import Patch

    shade = {"Low/Falling": "#d5ecd9", "Low/Rising": "#f3e6bf", "High/Rising": "#f2c9c4", "High/Falling": "#cddcee"}
    starts = readings.index.to_series().shift(1).fillna(readings.index[0] - pd.offsets.MonthEnd(1))
    vix = daily["VIXCLS"].dropna().loc[starts.iloc[0]:readings.index[-1]]
    n = 3 if states is not None else 2
    fig, axes = plt.subplots(n, 1, figsize=(13, 2.4 * n + 1.8), sharex=True,
                             gridspec_kw={"height_ratios": [2.4, 1, 1][:n]})
    ax = axes[0]
    for (t0, t1), reg in zip(zip(starts, readings.index), readings["vol_regime"]):
        ax.axvspan(t0, t1, color=shade[reg], lw=0)
    ax.plot(vix, color="black", lw=0.7, label="VIX")
    ax.plot(daily["VIXCLS"].dropna().rolling("365D").median().loc[vix.index], color="#6B4C9A", lw=1.4, ls="--",
            label="Trailing 12-month median")
    handles = ax.get_legend_handles_labels()[0] + [Patch(color=shade[r], label=f"{NICKNAMES[r]} ({r})")
                                                   for r in VOL_REGIMES]
    ax.legend(handles=handles, ncol=3, fontsize=8, loc="upper right")
    ax.set_ylabel("VIX")
    ax.set_title("Regime read at each month-end, shaded over the month it summarises", loc="left")
    chg = readings["credit_change_3m_bp"]
    axes[1].bar(chg.index, chg, width=25, color=np.where(chg > 0, "#9b2c2c", "#4393c3"))
    axes[1].axhline(0, color="black", lw=0.6)
    axes[1].set_title("IG credit spread, 3-month change (bp): red = widening", loc="left", fontsize=10)
    if states is not None:
        axes[2].fill_between(states.index, states["p_Stress"] + states["p_Transition"], color="#e8b4ae", step="mid",
                             label="P(Transition or Stress)")
        axes[2].set_ylim(0, 1.02)
        axes[2].set_title("HMM, filtered probability the state is not Calm", loc="left", fontsize=10)
    fig.tight_layout()
    return fig


def plot_heatmap(table: pd.DataFrame, title: str, cmap: str, vmin: float, vmax: float, fmt: str):
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots(figsize=(1.6 * table.shape[1] + 2.4, 0.42 * table.shape[0] + 1.4))
    values = table.to_numpy(dtype=float)
    image = ax.imshow(values, cmap=cmap, vmin=vmin, vmax=vmax, aspect="auto")
    ax.set_xticks(range(table.shape[1]), [str(c).replace(", ", "\n").replace(" | ", "\n") for c in table.columns])
    ax.set_yticks(range(table.shape[0]), table.index)
    ax.tick_params(length=0)
    for i in range(values.shape[0]):
        for j in range(values.shape[1]):
            ax.text(j, i, format(values[i, j], fmt), ha="center", va="center", fontsize=9)
    ax.set_title(title, loc="left")
    fig.colorbar(image, ax=ax, fraction=0.04, pad=0.02)
    fig.tight_layout()
    return fig


def plot_episodes(paths: dict[str, pd.DataFrame]):
    import matplotlib.dates as mdates
    import matplotlib.pyplot as plt

    fig, axes = plt.subplots(2, 2, figsize=(13, 7.5))
    for ax, (name, path) in zip(axes.ravel(), paths.items()):
        for asset in ASSETS:
            s = path[asset].dropna()
            ax.plot(s.index, s, color=STRATEGY_COLORS[asset], label=asset,
                    lw=2.0 if asset == BENCHMARK else 1.2, zorder=3 if asset == BENCHMARK else 2)
        ax.axhline(100, color="grey", lw=0.6)
        ax.set_title(name, loc="left")
        long = (path.index[-1] - path.index[0]).days > 60
        ax.xaxis.set_major_locator(mdates.MonthLocator(interval=2) if long else mdates.WeekdayLocator(byweekday=0))
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%b %Y" if long else "%d %b"))
    axes[0, 0].legend(ncol=3, fontsize=7, loc="lower left")
    fig.suptitle("Wealth inside each window, rebased to 100 at the first print", x=0.01, ha="left")
    fig.tight_layout()
    return fig
