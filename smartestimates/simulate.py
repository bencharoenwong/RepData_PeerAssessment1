"""Synthetic I/B/E/S-style data with known analyst skills, for end-to-end testing.

Economics, per firm j in industry k and fiscal quarter q:

    EPS = mu_j + sigma_j * (beta_j * I[k, b] + e[j, q])

I is a shock common to industry k in calendar quarter b; e is firm-specific. News on both
arrives gradually; a large share of a firm's news comes out with its previous report, which
is when most brokers revise (so revision clusters form as in real data).

Brokers see noisy signals of what is not yet public. A broker's industry-view error is
shared by every firm it covers in that industry and quarter; its firm-view error is
specific to each firm. Those two noise levels are the ground-truth skills. Forecasts are
Bayesian (they shrink noisy signals), so a noisier broker is less accurate, not more erratic.

Raw output uses WRDS column names, so the full mapping -> prepare -> engine path is
exercised. Data problems (split errors, duplicates, post-announcement estimates, ...) can
be injected at chosen rates; ``truth['corruptions']`` records which rows were hit.
"""
from __future__ import annotations

from dataclasses import dataclass, replace

import numpy as np
import pandas as pd

from .mappings import wrds
from .sources import FrameSource

_DAY = np.timedelta64(1, "D")


@dataclass(frozen=True)
class SimConfig:
    seed: int = 0
    n_industries: int = 6
    firms_per_industry: int = 20
    n_brokers: int = 110
    n_quarters: int = 20
    start: str = "2015-01-01"
    two_industry_prob: float = 0.3
    firms_covered: tuple[int, int] = (5, 12)
    coverage_turnover: float = 0.15
    # 'decomposed': industry and firm skill drawn independently; 'aligned': equal;
    # 'homogeneous': every broker the same.
    skill_mode: str = "decomposed"
    noise_range: tuple[float, float] = (0.3, 2.0)
    bias_mean: float = 0.03
    bias_sd: float = 0.05
    industry_sd: float = 1.0
    firm_sd: float = 1.0
    crash_quarters: tuple[int, ...] = ()
    crash_size: float = -3.0
    report_lag_days: tuple[int, int] = (20, 55)
    estimate_lead_days: int = 200
    revision_gap_days: float = 35.0
    post_report_revise_prob: float = 0.85
    news_steps: int = 8
    report_news_share: float = 0.35
    activation_lag_max: int = 2
    stop_prob: float = 0.01
    vendor_exclude_prob: float = 0.002
    missing_actual_prob: float = 0.01
    unknown_industry_frac: float = 0.0
    split_error_prob: float = 0.0
    decimal_error_prob: float = 0.0
    sign_error_prob: float = 0.0
    nan_prob: float = 0.0
    duplicate_prob: float = 0.0
    conflict_prob: float = 0.0
    post_announcement_prob: float = 0.0

    def dirty(self, scale: float = 1.0) -> "SimConfig":
        """The same world with realistic data problems injected."""
        return replace(
            self, split_error_prob=0.004 * scale, decimal_error_prob=0.001 * scale, sign_error_prob=0.001 * scale,
            nan_prob=0.002 * scale, duplicate_prob=0.01 * scale, conflict_prob=0.003 * scale,
            post_announcement_prob=0.02 * scale, unknown_industry_frac=0.05,
        )


@dataclass
class SimResult:
    raw: dict[str, pd.DataFrame]
    truth: dict[str, pd.DataFrame]
    config: SimConfig
    end: pd.Timestamp

    def source(self) -> FrameSource:
        return FrameSource(self.raw, wrds())

    def oracle_skills(self, remaining_var: float = 0.5) -> pd.DataFrame:
        """Expected relative MSE from the true noise levels (1 = average broker)."""
        b = self.truth["brokers"]
        c = self.config
        vi, vf = remaining_var * c.industry_sd ** 2, remaining_var * c.firm_sd ** 2
        ind = (b["sigma_industry"] * c.industry_sd) ** 2
        frm = (b["sigma_firm"] * c.firm_sd) ** 2
        post_i, post_f = vi * ind / (vi + ind), vf * frm / (vf + frm)
        total = post_i + post_f
        return pd.DataFrame({
            "estimator_id": b["broker_id"],
            "rel_total": total / total.mean(),
            "rel_industry": post_i / post_i.mean(),
            "rel_firm": post_f / post_f.mean(),
        })


def _quarter_end(start: pd.Timestamp, months: np.ndarray) -> np.ndarray:
    idx = start.month - 1 + months
    first = pd.to_datetime(pd.DataFrame({"year": start.year + idx // 12, "month": idx % 12 + 1, "day": 1}))
    return (first - pd.Timedelta(days=1)).to_numpy("datetime64[ns]")


def _days(d) -> np.ndarray:
    return (np.asarray(d, dtype="datetime64[ns]") - np.datetime64("1970-01-01", "ns")) / _DAY


def simulate(cfg: SimConfig = SimConfig()) -> SimResult:
    rng = np.random.default_rng(cfg.seed)
    start = pd.Timestamp(cfg.start)
    K, Q, M = cfg.n_industries, cfg.n_quarters, cfg.news_steps
    F = K * cfg.firms_per_industry

    # --- firms ---------------------------------------------------------------------------
    ind = np.arange(F) // cfg.firms_per_industry
    mu = rng.normal(1.0, 0.8, F)
    sigma = 0.04 + 0.08 * np.abs(mu)
    beta = rng.uniform(0.5, 1.5, F)
    shift = rng.choice([0, 0, 0, 0, 0, 0, 0, 0, 1, 2], F)
    lag = rng.integers(cfg.report_lag_days[0], cfg.report_lag_days[1] + 1, F)
    tickers = np.array([f"T{j:04d}" for j in range(F)], dtype=object)

    qq = np.arange(Q)
    pe = _quarter_end(start, (3 * (qq[None, :] + 1) + shift[:, None]).ravel()).reshape(F, Q)
    rep = pe + (lag[:, None] + rng.integers(-3, 4, (F, Q))) * _DAY
    rep_prev = np.concatenate([(rep[:, :1] - 91 * _DAY), rep[:, :-1]], axis=1)
    mid = pd.DatetimeIndex((pe - 45 * _DAY).ravel())
    bucket = ((mid.year - start.year) * 4 + mid.quarter - start.quarter).to_numpy().reshape(F, Q)
    bucket = np.clip(bucket, 0, None)
    NB = int(bucket.max()) + 1

    # --- news: industry (per calendar quarter) and firm (per fiscal quarter) --------------
    crash = np.zeros(NB)
    for b in cfg.crash_quarters:
        if 0 <= b < NB:
            crash[b] = cfg.crash_size
    u = cfg.industry_sd * rng.normal(0, 1 / np.sqrt(M), (K, NB, M)) + (crash / M)[None, :, None]
    shock_i = u.sum(axis=2)
    cum_i = np.concatenate([np.zeros((K, NB, 1)), np.cumsum(u, axis=2)], axis=2)
    cal0 = _quarter_end(start, 3 * np.arange(NB)) + _DAY
    t0_i = _days(cal0) - 60
    t1_i = _days(cal0) + 91 + 30
    dt_i = (t1_i - t0_i) / (M - 1)

    s0 = cfg.report_news_share
    share = np.concatenate([[s0], np.full(M - 1, (1 - s0) / (M - 1))])
    v = cfg.firm_sd * rng.normal(0, 1, (F, Q, M)) * np.sqrt(share)[None, None, :]
    shock_f = v.sum(axis=2)
    cum_f = np.concatenate([np.zeros((F, Q, 1)), np.cumsum(v, axis=2)], axis=2)
    rp_days = _days(rep_prev)
    dt_f = np.maximum((_days(rep) - 5 - rp_days) / (M - 1), 1.0)
    actual = mu[:, None] + sigma[:, None] * (beta[:, None] * shock_i[ind[:, None], bucket] + shock_f)

    # --- brokers, coverage and skills ------------------------------------------------------
    B = cfg.n_brokers
    lo, hi = cfg.noise_range
    draw = lambda n: np.exp(rng.uniform(np.log(lo), np.log(hi), n))
    if cfg.skill_mode == "decomposed":
        sig_i, sig_f = draw(B), draw(B)
    elif cfg.skill_mode == "aligned":
        sig_i = draw(B)
        sig_f = sig_i.copy()
    elif cfg.skill_mode == "homogeneous":
        sig_i = sig_f = np.full(B, np.sqrt(lo * hi))
    else:
        raise ValueError(f"unknown skill_mode {cfg.skill_mode!r}")
    bias = rng.normal(cfg.bias_mean, cfg.bias_sd, B)
    brokers = np.array([f"B{i:03d}" for i in range(B)], dtype=object)

    p_broker, p_firm = [], []
    for i in range(B):
        n_ind = 1 + int(rng.random() < cfg.two_industry_prob)
        for k in rng.choice(K, size=min(n_ind, K), replace=False):
            n = min(int(rng.integers(cfg.firms_covered[0], cfg.firms_covered[1] + 1)), cfg.firms_per_industry)
            firms = k * cfg.firms_per_industry + rng.choice(cfg.firms_per_industry, size=n, replace=False)
            p_broker += [i] * n
            p_firm += list(firms)
    p_broker, p_firm = np.array(p_broker), np.array(p_firm)
    P = len(p_broker)
    late = rng.random(P) < cfg.coverage_turnover
    q_start = np.where(late, rng.integers(0, max(Q // 2, 1), P), 0)
    early = rng.random(P) < cfg.coverage_turnover
    q_stop = np.where(early, np.minimum(Q - 1, q_start + 1 + rng.integers(0, Q, P)), Q - 1)
    nu = rng.normal(0, 1, (B, K, NB)) * (sig_i * cfg.industry_sd)[:, None, None]
    xi = rng.normal(0, 1, (P, Q)) * (sig_f[p_broker] * cfg.firm_sd)[:, None]

    # --- estimate dates: routine updates + revisions right after each report ------------
    pp, qx = np.meshgrid(np.arange(P), qq, indexing="ij")
    active = (qx >= q_start[:, None]) & (qx <= q_stop[:, None])
    pp, qx = pp[active], qx[active]
    jj = p_firm[pp]
    w1 = _days(rep[jj, qx]) - 1
    w0 = w1 + 1 - cfg.estimate_lead_days
    G = int(np.ceil(cfg.estimate_lead_days / cfg.revision_gap_days * 2.5)) + 2
    gaps = rng.exponential(cfg.revision_gap_days, (len(pp), G))
    gaps[:, 0] = rng.uniform(0, 25, len(pp))
    routine = w0[:, None] + np.cumsum(gaps, axis=1)
    ev_p = np.repeat(pp, G)
    ev_q = np.repeat(qx, G)
    ev_t = np.floor(routine.ravel())
    keep = ev_t <= np.repeat(w1, G)
    ev_p, ev_q, ev_t = ev_p[keep], ev_q[keep], ev_t[keep]
    for back in (1, 2):
        qb = qx - back
        rd = np.where(qb >= 0, _days(rep[jj, np.maximum(qb, 0)]), _days(rep_prev[jj, qx]) - 91 * (back - 1))
        t = rd + rng.integers(1, 4, len(pp))
        ok = (t >= w0) & (t <= w1) & (rng.random(len(pp)) < cfg.post_report_revise_prob)
        ev_p, ev_q, ev_t = np.concatenate([ev_p, pp[ok]]), np.concatenate([ev_q, qx[ok]]), np.concatenate([ev_t, t[ok]])
    ev = pd.DataFrame({"p": ev_p, "q": ev_q, "t": ev_t}).drop_duplicates().sort_values(["p", "q", "t"])
    end = pd.Timestamp(_quarter_end(start, np.array([3 * Q]))[0]) + pd.Timedelta(days=15)
    ev = ev[ev["t"] <= _days(np.array([end.to_datetime64()]))[0]]

    # Broker stops: no estimates after the stop for that quarter.
    first_t = ev.groupby(["p", "q"])["t"].min().rename("first")
    last_w = ev.groupby(["p", "q"])["t"].max().rename("last")
    pq = pd.concat([first_t, last_w], axis=1).reset_index()
    pq = pq[rng.random(len(pq)) < cfg.stop_prob]
    pq = pq[pq["last"] > pq["first"]]
    pq["stop"] = np.floor(pq["first"] + 1 + rng.random(len(pq)) * (pq["last"] - pq["first"]))
    ev = ev.merge(pq[["p", "q", "stop"]], on=["p", "q"], how="left")
    ev = ev[ev["stop"].isna() | (ev["t"] < ev["stop"])]
    ev_p, ev_q, t = ev["p"].to_numpy(), ev["q"].to_numpy(), ev["t"].to_numpy()

    # --- forecasts ------------------------------------------------------------------------
    i, j = p_broker[ev_p], p_firm[ev_p]
    k, b = ind[j], bucket[j, ev_q]
    n_i = np.clip(np.floor((t - t0_i[b]) / dt_i[b]) + 1, 0, M).astype(int)
    pub_i = cum_i[k, b, n_i]
    var_i = cfg.industry_sd ** 2 * (M - n_i) / M
    a_i = var_i / (var_i + (sig_i[i] * cfg.industry_sd) ** 2)
    view_i = pub_i + a_i * (shock_i[k, b] - pub_i + nu[i, k, b])
    rp = rp_days[j, ev_q]
    n_f = np.where(t >= rp, 1 + np.clip(np.floor((t - rp) / dt_f[j, ev_q]), 0, M - 1), 0).astype(int)
    pub_f = cum_f[j, ev_q, n_f]
    revealed = np.where(n_f >= 1, s0 + (1 - s0) * (n_f - 1) / (M - 1), 0.0)
    var_f = cfg.firm_sd ** 2 * (1 - revealed)
    a_f = var_f / (var_f + (sig_f[i] * cfg.firm_sd) ** 2)
    view_f = pub_f + a_f * (shock_f[j, ev_q] - pub_f + xi[ev_p, ev_q])
    value = mu[j] + sigma[j] * (beta[j] * view_i + view_f + bias[i])

    est_date = np.datetime64("1970-01-01", "ns") + t.astype(np.int64) * _DAY
    detail = pd.DataFrame({
        "TICKER": tickers[j],
        "ESTIMATOR": brokers[i],
        "ANALYS": brokers[i] + "A",
        "FPI": np.where(t >= rp, "6", "7"),
        "MEASURE": "EPS",
        "VALUE": np.round(value, 4),
        "FPEDATS": pe[j, ev_q],
        "ANNDATS": est_date,
        "ACTDATS": est_date + rng.integers(0, cfg.activation_lag_max + 1, len(t)) * _DAY,
        "CURR": "USD",
        "PDF": "D",
        "EXCLUDED": (rng.random(len(t)) < cfg.vendor_exclude_prob).astype(int),
    })

    # --- actuals, securities, stops, prices -------------------------------------------------
    fj, fq = np.meshgrid(np.arange(F), qq, indexing="ij")
    actuals = pd.DataFrame({
        "TICKER": tickers[fj.ravel()], "PENDS": pe.ravel(), "PDICITY": "QTR",
        "VALUE": np.round(actual.ravel(), 4), "ANNDATS": rep.ravel(), "CURR_ACT": "USD",
    })
    actuals = actuals[(actuals["ANNDATS"] <= end) & (rng.random(len(actuals)) >= cfg.missing_actual_prob)]
    industry = np.array([f"IND{x}" for x in ind], dtype=object)
    industry[rng.random(F) < cfg.unknown_industry_frac] = np.nan
    securities = pd.DataFrame({"TICKER": tickers, "INDUSTRY": industry})
    stops = pd.DataFrame({
        "TICKER": tickers[p_firm[pq["p"].to_numpy()]],
        "ESTIMATOR": brokers[p_broker[pq["p"].to_numpy()]],
        "FPEDATS": pe[p_firm[pq["p"].to_numpy()], pq["q"].to_numpy()],
        "ASTPDATS": np.datetime64("1970-01-01", "ns") + pq["stop"].to_numpy().astype(np.int64) * _DAY,
    })
    months = pd.date_range(start, end, freq="ME")
    level = np.maximum(np.abs(mu), 0.25) * 4 * 16
    path = level[:, None] * np.exp(np.cumsum(rng.normal(0, 0.08, (F, len(months))), axis=1))
    prices = pd.DataFrame({
        "TICKER": np.repeat(tickers, len(months)),
        "DATE": np.tile(months.to_numpy(), F),
        "PRICE": np.round(path.ravel(), 2),
    })

    detail, corruptions = _corrupt(detail, actuals, cfg, rng)

    sig_med_i, sig_med_f = np.median(sig_i), np.median(sig_f)
    archetype = np.select(
        [(sig_i <= sig_med_i) & (sig_f <= sig_med_f), (sig_i <= sig_med_i), (sig_f <= sig_med_f)],
        ["generalist", "macro specialist", "stock picker"], default="noisy",
    )
    truth = {
        "brokers": pd.DataFrame({"broker_id": brokers, "sigma_industry": sig_i, "sigma_firm": sig_f,
                                 "bias": bias, "archetype": archetype}),
        "firms": pd.DataFrame({"security_id": tickers, "industry": [f"IND{x}" for x in ind], "mu": mu,
                               "sigma": sigma, "beta": beta, "fiscal_shift_months": shift}),
        "corruptions": corruptions,
    }
    raw = {"estimates": detail, "actuals": actuals.reset_index(drop=True), "securities": securities,
           "stops": stops, "prices": prices}
    return SimResult(raw=raw, truth=truth, config=cfg, end=end)


def _corrupt(detail: pd.DataFrame, actuals: pd.DataFrame, cfg: SimConfig, rng) -> tuple[pd.DataFrame, pd.DataFrame]:
    d = detail.reset_index(drop=True)
    n = len(d)
    kinds = np.full(n, "", dtype=object)
    roll = rng.random(n)
    edges = np.cumsum([cfg.split_error_prob, cfg.decimal_error_prob, cfg.sign_error_prob, cfg.nan_prob])
    split = roll < edges[0]
    factor = rng.choice([2.0, 3.0, 10.0], n) ** rng.choice([1, -1], n)
    d.loc[split, "VALUE"] = d.loc[split, "VALUE"] * factor[split]
    kinds[split] = "split"
    dec = (roll >= edges[0]) & (roll < edges[1])
    d.loc[dec, "VALUE"] = d.loc[dec, "VALUE"] * 100
    kinds[dec] = "decimal"
    sign = (roll >= edges[1]) & (roll < edges[2])
    d.loc[sign, "VALUE"] = -d.loc[sign, "VALUE"]
    kinds[sign] = "sign"
    nan = (roll >= edges[2]) & (roll < edges[3])
    d.loc[nan, "VALUE"] = np.nan
    kinds[nan] = "nan"
    parts, part_kinds = [d], [kinds]

    dup = d[rng.random(n) < cfg.duplicate_prob]
    parts.append(dup)
    part_kinds.append(np.full(len(dup), "duplicate", dtype=object))
    conf = d[rng.random(n) < cfg.conflict_prob].copy()
    conf["VALUE"] = conf["VALUE"] * (1 + 0.3 * rng.normal(0, 1, len(conf)))
    parts.append(conf)
    part_kinds.append(np.full(len(conf), "conflict", dtype=object))
    if cfg.post_announcement_prob > 0 and len(actuals):
        rep = actuals[rng.random(len(actuals)) < cfg.post_announcement_prob]
        donors = d.drop_duplicates("TICKER").set_index("TICKER")
        rep = rep[rep["TICKER"].isin(donors.index)]
        post = donors.loc[rep["TICKER"]].reset_index()
        post["FPEDATS"] = rep["PENDS"].to_numpy()
        post["ANNDATS"] = rep["ANNDATS"].to_numpy() + rng.integers(0, 10, len(rep)) * _DAY
        post["ACTDATS"] = post["ANNDATS"]
        post["VALUE"] = rep["VALUE"].to_numpy() * (1 + 0.01 * rng.normal(0, 1, len(rep)))
        post["FPI"] = "6"
        parts.append(post[d.columns])
        part_kinds.append(np.full(len(post), "post_announcement", dtype=object))
    out = pd.concat(parts, ignore_index=True)
    kinds_all = np.concatenate(part_kinds)
    corruptions = pd.DataFrame({"row": np.flatnonzero(kinds_all != ""), "kind": kinds_all[kinds_all != ""]})
    return out, corruptions
