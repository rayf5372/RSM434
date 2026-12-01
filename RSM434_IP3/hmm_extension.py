"""Extension checks behind the HMM, credit-signal and playbook slides.

Run `python hmm_extension.py` to print the tables and write output/hmm_extension.xlsx. Uses the files Step 2 saved
and the same helpers as the step notebooks.
"""

from __future__ import annotations

import os
import warnings

import numpy as np
import pandas as pd

import ip3

warnings.filterwarnings("ignore")
os.environ.setdefault("LOKY_MAX_CPU_COUNT", "1")

REALTIME_START = 48  # first refit uses the 49 month-ends Aug 2008 to Aug 2012
REALTIME_RESTARTS = 4


def signal_overlap(readings: pd.DataFrame) -> dict:
    """How the credit and slope signals line up with the two volatility signals, and how long each reading lasts."""
    rd = readings
    high = rd["vix"] > rd["vix_median_12m"]
    rising = rd["vix_change_1m"] > 0
    wide = rd["credit_change_3m_bp"] > 0
    steep = rd["slope_change_3m_bp"] > 0
    gap = rd["vix"] - rd["vix_median_12m"]

    def phi(a, b):
        return float(np.corrcoef(a.astype(float), b.astype(float))[0, 1])

    def mean_run(s):
        return float(s.groupby((s != s.shift()).cumsum()).size().mean())

    def switches_per_year(s):
        return float((s != s.shift()).iloc[1:].sum() / (len(s) - 1) * 12)

    persistence = pd.DataFrame({
        name: {"mean run (months)": mean_run(s), "switches per year": switches_per_year(s)}
        for name, s in [("2x2 grid", rd["vol_regime"]), ("VIX level", high), ("VIX direction", rising),
                        ("credit", wide), ("2s5s slope", steep)]
    }).T
    return {
        "phi_level_credit": phi(high, wide),
        "phi_direction_credit": phi(rising, wide),
        "phi_level_slope": phi(high, steep),
        "phi_direction_slope": phi(rising, steep),
        "corr_credit_vs_vix_gap": float(rd["credit_change_3m_bp"].corr(gap)),
        "corr_slope_vs_vix_gap": float(rd["slope_change_3m_bp"].corr(gap)),
        "agree_level_credit": float((high == wide).mean()),
        "disagree_months": int((high != wide).sum()),
        "persistence": persistence,
    }


def calm_credit_followthrough(readings: pd.DataFrame, levels: pd.DataFrame) -> pd.DataFrame:
    """After a Calm reading: chance of a Stress reading within 3 month-ends, and the S&P over the next 6 months."""
    rd = readings
    stress_next3 = pd.Series(
        [(rd["vol_regime"].iloc[i + 1:i + 4] == "High/Rising").any() if i + 3 < len(rd) else np.nan for i in range(len(rd))],
        index=rd.index, dtype=float,
    )
    spx = levels["SPX_TR"]
    fwd6 = (spx.shift(-6) / spx - 1).reindex(rd.index)
    rows = {}
    for credit in ip3.CREDIT_STATES:
        mask = (rd["vol_regime"] == "Low/Falling") & (rd["credit_signal"] == credit)
        rows[credit] = {
            "month-ends": int(mask.sum()),
            "Stress within 3 month-ends": stress_next3[mask].mean(),
            "S&P next 6 months": fwd6[mask].mean(),
            "share of 6-month S&P returns below -5%": (fwd6[mask].dropna() < -0.05).mean(),
        }
    return pd.DataFrame(rows).T


def credit_paths(readings: pd.DataFrame, daily: pd.DataFrame, before: int = 5, after: int = 2) -> pd.DataFrame:
    """3-month credit-spread change (bp) at the month-ends before and after each case-study window opens."""
    signals = ip3.compute_signals(daily, ip3.month_end_calendar(daily))
    rows = []
    for ep in ip3.EPISODES:
        start = pd.Timestamp(ep["start"])
        prior = signals.index[signals.index < start]
        inside = signals.index[signals.index >= start]
        dates = list(prior[-before:]) + list(inside[:after])
        for k, d in enumerate(dates):
            rows.append({
                "episode": ep["name"], "month_end": d, "position": k - before + 1,
                "credit_bp": signals.at[d, "credit_bp"], "credit_change_3m_bp": signals.at[d, "credit_change_3m_bp"],
            })
    return pd.DataFrame(rows)


def filtered_states(hmm: dict) -> pd.Series:
    """Most likely state given data up to each month-end (argmax of the filtered probabilities)."""
    probs = hmm["frame"][[f"p_{s}" for s in ip3.HMM_STATES]]
    return probs.idxmax(axis=1).str.replace("p_", "", regex=False).rename("hmm_filtered")


def realtime_states(readings: pd.DataFrame, start: int = REALTIME_START, restarts: int = REALTIME_RESTARTS) -> pd.DataFrame:
    """Refit the HMM at every month-end on data up to that date only (standardized on that history too).

    States are ordered by mean log VIX in each refit, as in `ip3.fit_hmm`."""
    from hmmlearn.hmm import GaussianHMM

    frame = readings[["vix", "vix_change_1m", "credit_change_3m_bp"]].dropna().copy()
    frame["log_vix"] = np.log(frame["vix"].astype(float))
    raw_all = frame[list(ip3.HMM_FEATURES)].to_numpy(dtype=float)
    out = {}
    for t in range(start, len(frame)):
        raw = raw_all[:t + 1]
        mu, sd = raw.mean(axis=0), raw.std(axis=0)
        features = (raw - mu) / sd
        best, best_score = None, -np.inf
        for r in range(restarts):
            model = GaussianHMM(n_components=3, covariance_type="full", n_iter=200, tol=1e-4,
                                random_state=ip3.HMM_SEED + r, min_covar=1e-3, verbose=False)
            model.fit(features)
            score = model.score(features)
            if score > best_score:
                best, best_score = model, score
        ip3._permute_hmm(best, np.argsort(best.means_[:, 0]))
        probs = ip3._filtered_probs(best, features)[-1]
        out[frame.index[t]] = {
            "hmm_realtime": ip3.HMM_STATES[int(np.argmax(probs))],
            "p_stress_realtime": float(probs[2]),
            "calm_state_vix": float(np.exp(best.means_[0, 0] * sd[0] + mu[0])),
        }
    return pd.DataFrame(out).T


def _grouped(paired: pd.DataFrame, labels: pd.Series, order: list[str]) -> pd.DataFrame:
    frame = paired.assign(_g=labels)
    frame = frame[frame["_g"].notna()]
    ip3.REGIME_ORDER["_g"] = order
    return ip3.performance_table(frame, "_g"), ip3.stability_table(frame, "_g")


def stress_split(paired: pd.DataFrame, state_at_signal: pd.Series) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Stress (High/Rising) months split by whether the HMM read Calm at the same month-end."""
    hmm = paired["signal_date"].map(state_at_signal)
    labels = pd.Series(np.where(paired["vol_regime"] != "High/Rising", None,
                                np.where(hmm == "Calm", "Stress | HMM Calm", "Stress | HMM Transition/Stress")),
                       index=paired.index)
    labels = labels.where(hmm.notna())
    return _grouped(paired, labels, ["Stress | HMM Calm", "Stress | HMM Transition/Stress"])


def stress_credit_split(paired: pd.DataFrame, state_at_signal: pd.Series) -> pd.DataFrame:
    """Stress months split by credit and by HMM Calm versus not."""
    hmm = paired["signal_date"].map(state_at_signal)
    lab = paired["credit_signal"] + " | " + np.where(hmm == "Calm", "HMM Calm", "HMM Transition/Stress")
    labels = lab.where(paired["vol_regime"] == "High/Rising")
    order = [f"{c} | {h}" for c in ("Widening", "Tightening") for h in ("HMM Calm", "HMM Transition/Stress")]
    return _grouped(paired, labels, order)[0]


def by_state(paired: pd.DataFrame, state_at_signal: pd.Series) -> tuple[pd.DataFrame, pd.DataFrame]:
    return _grouped(paired, paired["signal_date"].map(state_at_signal), list(ip3.HMM_STATES))


def vix_level_split(paired: pd.DataFrame, threshold: float = 20.0) -> pd.DataFrame:
    """The simple proxy: Stress months with VIX below or above `threshold` at the month-end."""
    labels = pd.Series(np.where(paired["vix"] >= threshold, f"VIX >= {threshold:g}", f"VIX < {threshold:g}"),
                       index=paired.index).where(paired["vol_regime"] == "High/Rising")
    return _grouped(paired, labels, [f"VIX < {threshold:g}", f"VIX >= {threshold:g}"])[0]


def run() -> dict:
    daily, readings, paired = ip3.load_processed()
    levels = pd.read_csv(ip3.PROCESSED / "month_end_levels.csv", index_col=0, parse_dates=True)
    hmm = ip3.fit_hmm(readings)
    filt = filtered_states(hmm)
    rt = realtime_states(readings)
    overlap = signal_overlap(readings)
    split, split_halves = stress_split(paired, filt)
    rt_split, _ = stress_split(paired, rt["hmm_realtime"])
    state_perf, state_halves = by_state(paired, filt)
    rt_state_perf, _ = by_state(paired, rt["hmm_realtime"])
    common = filt.to_frame().join(rt, how="inner")
    return {
        "daily": daily, "readings": readings, "paired": paired, "hmm": hmm, "filtered": filt, "realtime": rt,
        "overlap": overlap,
        "calm_followthrough": calm_credit_followthrough(readings, levels),
        "credit_paths": credit_paths(readings, daily),
        "stress_split": split, "stress_split_halves": split_halves,
        "stress_credit_split": stress_credit_split(paired, filt),
        "stress_split_realtime": rt_split,
        "vix20_split": vix_level_split(paired),
        "state_perf": state_perf, "state_halves": state_halves, "state_perf_realtime": rt_state_perf,
        "realtime_agreement": float((common["hmm_filtered"] == common["hmm_realtime"]).mean()),
        "realtime_crosstab": pd.crosstab(common["hmm_filtered"], common["hmm_realtime"]),
        "filtered_by_regime": pd.crosstab(paired["vol_regime"], paired["signal_date"].map(filt)).reindex(
            index=ip3.VOL_REGIMES, columns=list(ip3.HMM_STATES), fill_value=0),
    }


if __name__ == "__main__":
    pd.set_option("display.width", 200)
    pd.set_option("display.max_columns", 20)
    res = run()
    ov = res["overlap"]
    print("Credit vs the grid: phi with VIX level", round(ov["phi_level_credit"], 2), "with direction", round(ov["phi_direction_credit"], 2))
    print("Correlation of the 3-month credit change with VIX minus its median:", round(ov["corr_credit_vs_vix_gap"], 2))
    print("Slope vs the grid: phi with level", round(ov["phi_level_slope"], 2), "with direction", round(ov["phi_direction_slope"], 2))
    print(ov["persistence"].round(1))
    print(res["calm_followthrough"].round(3))
    print(res["credit_paths"].pivot(index="episode", columns="position", values="credit_change_3m_bp"))
    for key in ("stress_split", "stress_split_realtime", "stress_credit_split", "vix20_split", "state_perf"):
        print(f"\n{key}: Sharpe")
        print(res[key].pivot(index="group", columns="asset", values="sharpe").reindex(columns=ip3.ASSETS).round(2))
    print("\nReal-time refit agreement with the full-sample filtered state:", round(res["realtime_agreement"], 3))
    print(res["realtime_crosstab"])
    with pd.ExcelWriter(ip3.OUTPUT / "hmm_extension.xlsx") as xl:
        ov["persistence"].to_excel(xl, sheet_name="Signal persistence")
        res["calm_followthrough"].to_excel(xl, sheet_name="Calm credit follow-through")
        res["credit_paths"].to_excel(xl, sheet_name="Credit paths", index=False)
        for key in ("stress_split", "stress_split_halves", "stress_credit_split", "stress_split_realtime", "vix20_split",
                    "state_perf", "state_halves", "state_perf_realtime"):
            res[key].to_excel(xl, sheet_name=key[:31], index=False)
        res["realtime"].to_excel(xl, sheet_name="Real-time states")
        res["realtime_crosstab"].to_excel(xl, sheet_name="Real-time vs full-sample")
    print("Wrote output/hmm_extension.xlsx")
