
### RMSE change, weighting only: vs the filtered mean (5 seeds; mean, with seeds improved and mean t)

t: squared-error improvement, one observation per target, clustered by security and report quarter (about 11 quarters per world, so |t| > 2.2 is significant at 5%).

| scenario | method | level scale | seeds better | t | price scale | seeds better |
|---|---|---|---|---|---|---|
| decomposed | est_recency | -0.4% | 5/5 | 1.7 | -0.3% | 5/5 |
| decomposed | est_accuracy | -3.5% | 5/5 | 5.1 | -3.4% | 5/5 |
| decomposed | est_decomposed | -5.3% | 5/5 | 4.5 | -4.9% | 5/5 |
| aligned | est_recency | -0.4% | 5/5 | 1.5 | -0.4% | 5/5 |
| aligned | est_accuracy | -6.3% | 5/5 | 4.8 | -6.5% | 5/5 |
| aligned | est_decomposed | -9.1% | 5/5 | 4.3 | -8.6% | 5/5 |
| null | est_recency | -0.2% | 4/5 | 0.9 | -0.3% | 5/5 |
| null | est_accuracy | -0.2% | 4/5 | 0.8 | -0.2% | 2/5 |
| null | est_decomposed | -0.3% | 3/5 | 0.4 | +0.0% | 2/5 |
| dirty | est_recency | -0.3% | 5/5 | 1.3 | -0.3% | 4/5 |
| dirty | est_accuracy | -3.3% | 5/5 | 4.8 | -3.3% | 5/5 |
| dirty | est_decomposed | -5.1% | 5/5 | 4.2 | -5.0% | 5/5 |
| crash | est_recency | -1.0% | 5/5 | 2.0 | -0.7% | 5/5 |
| crash | est_accuracy | -4.0% | 5/5 | 2.8 | -3.6% | 5/5 |
| crash | est_decomposed | -5.7% | 5/5 | 3.0 | -5.0% | 5/5 |
| sparse | est_recency | -0.3% | 4/5 | 1.0 | -0.3% | 4/5 |
| sparse | est_accuracy | -1.4% | 5/5 | 2.3 | -1.3% | 5/5 |
| sparse | est_decomposed | -2.4% | 5/5 | 2.1 | -2.0% | 5/5 |

### RMSE change, cleaning + weighting: vs the vendor-style mean (5 seeds; mean, with seeds improved and mean t)

t: squared-error improvement, one observation per target, clustered by security and report quarter (about 11 quarters per world, so |t| > 2.2 is significant at 5%).

| scenario | method | level scale | seeds better | t | price scale | seeds better |
|---|---|---|---|---|---|---|
| decomposed | est_recency | +0.1% | 1/5 | 0.3 | +0.0% | 3/5 |
| decomposed | est_accuracy | -3.1% | 5/5 | 5.4 | -3.1% | 5/5 |
| decomposed | est_decomposed | -5.0% | 5/5 | 4.6 | -4.6% | 5/5 |
| decomposed | filtered_mean | +0.4% | 1/5 | -1.1 | +0.4% | 0/5 |
| aligned | est_recency | +0.5% | 0/5 | -0.4 | -0.1% | 4/5 |
| aligned | est_accuracy | -5.6% | 5/5 | 4.5 | -6.3% | 5/5 |
| aligned | est_decomposed | -8.3% | 5/5 | 4.4 | -8.4% | 5/5 |
| aligned | filtered_mean | +0.8% | 0/5 | -1.6 | +0.3% | 0/5 |
| null | est_recency | +0.5% | 1/5 | -0.5 | +0.3% | 0/5 |
| null | est_accuracy | +0.5% | 1/5 | -0.5 | +0.3% | 1/5 |
| null | est_decomposed | +0.4% | 1/5 | -0.4 | +0.5% | 1/5 |
| null | filtered_mean | +0.7% | 0/5 | -1.9 | +0.5% | 0/5 |
| dirty | est_recency | -74.6% | 5/5 | 9.4 | -91.2% | 5/5 |
| dirty | est_accuracy | -75.4% | 5/5 | 9.4 | -91.5% | 5/5 |
| dirty | est_decomposed | -75.8% | 5/5 | 9.5 | -91.7% | 5/5 |
| dirty | filtered_mean | -74.5% | 5/5 | 9.4 | -91.2% | 5/5 |
| crash | est_recency | -1.1% | 5/5 | 1.7 | -0.6% | 5/5 |
| crash | est_accuracy | -4.1% | 5/5 | 2.6 | -3.5% | 5/5 |
| crash | est_decomposed | -5.8% | 5/5 | 2.8 | -4.9% | 5/5 |
| crash | filtered_mean | -0.1% | 4/5 | 0.6 | +0.1% | 2/5 |
| sparse | est_recency | -0.2% | 4/5 | 0.2 | -0.1% | 4/5 |
| sparse | est_accuracy | -1.3% | 5/5 | 1.8 | -1.2% | 5/5 |
| sparse | est_decomposed | -2.3% | 5/5 | 1.9 | -1.8% | 5/5 |
| sparse | filtered_mean | +0.1% | 1/5 | -0.6 | +0.2% | 0/5 |

### Decomposed vs filtered mean by horizon (days to the report, level scale)

| scenario | 1-30d | 31-90d | 91-180d | 181-400d |
|---|---|---|---|---|
| decomposed | -7.5% | -4.9% | -5.6% | -3.2% |
| aligned | -10.5% | -9.1% | -9.6% | -5.8% |
| null | -3.3% | -0.4% | +0.5% | -0.0% |
| dirty | -7.3% | -4.8% | -5.3% | -3.1% |
| crash | -8.3% | -5.2% | -6.0% | -3.4% |
| sparse | -3.1% | -2.0% | -2.7% | -1.4% |

### Measured vs true skills (oracle), vs filtered mean, level scale

| scenario | accuracy (measured) | accuracy (true skills) | decomposed (measured) | decomposed (true skills) |
|---|---|---|---|---|
| decomposed | -3.5% | -8.5% | -5.3% | -11.0% |
| aligned | -6.3% | -15.8% | -9.1% | -15.8% |
| null | -0.2% | -0.2% | -0.3% | -0.2% |
| dirty | -3.3% | -8.1% | -5.1% | -10.1% |
| crash | -4.0% | -9.5% | -5.7% | -11.2% |
| sparse | -1.4% | -4.1% | -2.4% | -4.6% |

### Predicted surprise (|PS| >= 2%, last as-of within 30 days of the report) and skill recovery

Hit rate: share of signals whose sign matches the actual surprise. Base rate: what a sign drawn with the same up/down mix would hit (the bar to clear).

| scenario | signals per seed | coverage | hit rate | base rate | industry skill rho | firm skill rho | industry vs true firm rho |
|---|---|---|---|---|---|---|---|
| decomposed | 217 | 0.166 | 0.814 | 0.505 | 0.42 | 0.59 | 0.28 |
| aligned | 249 | 0.189 | 0.838 | 0.503 | 0.60 | 0.75 | 0.60 |
| null | 198 | 0.152 | 0.776 | 0.505 |  |  |  |
| dirty | 276 | 0.211 | 0.846 | 0.503 | 0.43 | 0.58 | 0.28 |
| crash | 265 | 0.203 | 0.848 | 0.529 | 0.54 | 0.60 | 0.23 |
| sparse | 116 | 0.204 | 0.763 | 0.502 | 0.41 | 0.54 | 0.30 |

### Data problems injected vs caught (dirty scenario, summed over seeds)

| problem | injected rows | caught by |
|---|---|---|
| exact duplicates | 8821 | prepare: 8803 dropped |
| conflicting duplicates | 2659 | prepare: 2652 dropped |
| NaN values | 1711 | prepare: 1736 dropped |
| estimates dated on/after the actual | 229 | prepare: 229 dropped |
| split / decimal / sign errors | 5218 rows | outlier rule: 7612 exclusions across all as-of dates |

### Sensitivity (decomposed scenario, vs filtered mean, level scale)

| variant | recency | accuracy | decomposed |
|---|---|---|---|
| default | -0.3% | -3.5% | -5.0% |
| light_shrinkage | -0.3% | -4.1% | -5.6% |
| no_cluster | -0.2% | -3.6% | -5.2% |
| no_recency | -0.0% | -3.3% | -4.8% |
| recency_90d | -0.2% | -3.5% | -5.0% |
| strong_shrinkage | -0.3% | -2.8% | -4.1% |

### Signals from broker detail (engine output): rank IC with the next surprise vs consensus (one row per target, last as-of 1-30 days before the report; ICs by report season)

Mean of per-season ICs across seeds; in brackets the mean t-stat of the pooled rank slope, clustered by security and season (date).

| signal | decomposed | aligned | null | dirty | crash | sparse |
|---|---|---|---|---|---|---|
| ps | +0.480 (+16.1) | +0.527 (+19.5) | +0.365 (+10.8) | +0.529 (+20.5) | +0.482 (+16.2) | +0.303 (+10.8) |
| ps_accuracy | +0.470 (+15.5) | +0.525 (+20.9) | +0.382 (+11.0) | +0.523 (+19.2) | +0.471 (+16.3) | +0.325 (+11.8) |
| ps_recency | +0.414 (+12.7) | +0.405 (+16.1) | +0.386 (+11.2) | +0.476 (+16.2) | +0.415 (+13.1) | +0.298 (+11.2) |
| ps_skill | +0.278 (+8.8) | +0.405 (+12.0) | +0.018 (+0.6) | +0.244 (+7.1) | +0.284 (+8.5) | +0.111 (+3.4) |
| ps_industry_skill | +0.145 (+3.2) | +0.241 (+5.6) | +0.023 (+0.7) | +0.133 (+2.9) | +0.174 (+3.9) | +0.065 (+1.6) |
| ps_firm_skill | +0.235 (+8.2) | +0.328 (+10.8) | +0.010 (+0.3) | +0.204 (+7.2) | +0.227 (+8.1) | +0.100 (+3.1) |
| ps_industry | +0.194 (+5.3) | +0.228 (+5.9) | +0.170 (+5.0) | +0.164 (+4.3) | +0.214 (+5.8) | +0.030 (+0.9) |
| ps_firm | +0.359 (+12.4) | +0.422 (+15.1) | +0.269 (+10.0) | +0.333 (+11.6) | +0.356 (+13.3) | +0.253 (+8.7) |
| ps_clean | +0.065 (+2.4) | +0.032 (+1.2) | +0.048 (+1.8) | +0.239 (+9.8) | +0.073 (+2.7) | +0.055 (+2.2) |
| rev_4w | +0.327 (+9.9) | +0.332 (+11.3) | +0.299 (+9.1) | +0.207 (+7.3) | +0.327 (+9.2) | +0.144 (+4.3) |
| breadth | +0.282 (+10.2) | +0.279 (+9.9) | +0.259 (+8.1) | +0.251 (+10.0) | +0.264 (+8.7) | +0.091 (+2.6) |
| cluster_30d | +0.026 (+1.0) | -0.006 (+0.1) | +0.013 (+0.7) | +0.027 (+1.1) | +0.029 (+1.1) | +0.003 (-0.1) |
| sue | -0.024 (-0.7) | -0.021 (-0.7) | -0.008 (-0.3) | -0.022 (-0.7) | +0.009 (+0.1) | -0.013 (-0.4) |
| peer_sue | +0.365 (+7.3) | +0.356 (+7.1) | +0.340 (+6.1) | +0.254 (+4.7) | +0.342 (+6.9) | +0.257 (+5.1) |

### Signals from broker detail (engine output): rank IC with the return from the next close to the close one trading day after the report (last as-of where that trade was possible)

Mean of per-season ICs across seeds; in brackets the mean t-stat of the pooled rank slope, clustered by security and season (date).

| signal | decomposed | aligned | null | dirty | crash | sparse |
|---|---|---|---|---|---|---|
| ps | +0.121 (+4.7) | +0.146 (+6.6) | +0.097 (+3.9) | +0.114 (+4.4) | +0.121 (+4.8) | +0.088 (+3.6) |
| ps_accuracy | +0.114 (+4.5) | +0.143 (+5.8) | +0.098 (+4.3) | +0.109 (+4.3) | +0.115 (+4.6) | +0.095 (+3.6) |
| ps_recency | +0.092 (+3.3) | +0.100 (+4.0) | +0.100 (+4.1) | +0.089 (+3.4) | +0.093 (+3.6) | +0.090 (+3.1) |
| ps_skill | +0.092 (+3.3) | +0.123 (+5.0) | +0.013 (+0.6) | +0.088 (+3.2) | +0.099 (+3.7) | +0.032 (+1.1) |
| ps_industry_skill | +0.057 (+2.3) | +0.075 (+2.8) | +0.034 (+1.4) | +0.066 (+2.8) | +0.070 (+2.3) | +0.014 (+0.4) |
| ps_firm_skill | +0.078 (+2.7) | +0.104 (+3.8) | -0.003 (+0.0) | +0.071 (+2.5) | +0.076 (+2.8) | +0.024 (+0.9) |
| ps_industry | +0.060 (+2.4) | +0.050 (+1.6) | +0.052 (+1.9) | +0.054 (+2.0) | +0.071 (+2.7) | -0.020 (-1.0) |
| ps_firm | +0.082 (+3.5) | +0.125 (+4.3) | +0.063 (+2.2) | +0.088 (+3.8) | +0.079 (+3.8) | +0.092 (+4.3) |
| ps_clean | +0.010 (+0.5) | +0.007 (+0.3) | +0.026 (+0.9) | +0.019 (+0.9) | +0.004 (+0.2) | +0.015 (+0.4) |
| rev_4w | +0.100 (+3.0) | +0.095 (+3.2) | +0.077 (+2.3) | +0.091 (+2.8) | +0.101 (+2.8) | +0.040 (+1.1) |
| breadth | +0.087 (+2.8) | +0.082 (+2.5) | +0.071 (+2.2) | +0.087 (+2.9) | +0.084 (+2.8) | +0.023 (+0.6) |
| cluster_30d | -0.015 (-0.2) | +0.008 (+0.3) | -0.004 (-0.3) | -0.014 (-0.0) | -0.014 (-0.2) | +0.004 (+0.3) |
| sue | +0.004 (+0.1) | +0.007 (+0.3) | +0.011 (+0.5) | +0.003 (+0.0) | +0.019 (+0.5) | -0.003 (-0.1) |
| peer_sue | +0.126 (+3.4) | +0.110 (+2.8) | +0.115 (+3.0) | +0.097 (+2.4) | +0.124 (+3.1) | +0.101 (+2.6) |

### Signals from broker detail (engine output): rank IC with the 21-day return minus the industry mean (as-of dates at least 21 days apart)

Mean of per-season ICs across seeds; in brackets the mean t-stat of the pooled rank slope, clustered by security and season (date).

| signal | decomposed | aligned | null | dirty | crash | sparse |
|---|---|---|---|---|---|---|
| ps | +0.015 (+1.3) | +0.007 (+0.4) | +0.002 (+0.2) | +0.015 (+1.3) | +0.018 (+1.5) | +0.009 (+0.6) |
| ps_accuracy | +0.019 (+1.6) | +0.003 (+0.2) | +0.001 (+0.1) | +0.017 (+1.4) | +0.020 (+1.7) | +0.010 (+0.8) |
| ps_recency | +0.019 (+1.5) | -0.002 (-0.0) | +0.001 (+0.1) | +0.015 (+1.3) | +0.020 (+1.6) | +0.006 (+0.4) |
| ps_skill | +0.001 (+0.1) | +0.018 (+1.4) | +0.004 (+0.3) | +0.003 (+0.3) | +0.004 (+0.4) | +0.004 (+0.3) |
| ps_industry_skill | -0.006 (-0.5) | +0.006 (+0.6) | -0.001 (-0.0) | -0.004 (-0.4) | -0.003 (-0.2) | -0.004 (-0.3) |
| ps_firm_skill | +0.006 (+0.5) | +0.017 (+1.3) | +0.007 (+0.5) | +0.007 (+0.5) | +0.009 (+0.7) | +0.008 (+0.6) |
| ps_industry | +0.001 (+0.1) | +0.004 (+0.3) | +0.010 (+0.8) | +0.002 (+0.2) | +0.002 (+0.2) | -0.003 (-0.2) |
| ps_firm | +0.006 (+0.5) | +0.008 (+0.6) | -0.009 (-0.7) | +0.006 (+0.4) | +0.010 (+0.7) | +0.008 (+0.6) |
| ps_clean | +0.005 (+0.4) | +0.000 (+0.2) | +0.002 (+0.2) | +0.005 (+0.4) | +0.007 (+0.5) | +0.003 (+0.5) |
| rev_4w | +0.005 (+0.5) | +0.001 (+0.2) | -0.004 (-0.3) | +0.004 (+0.3) | +0.005 (+0.5) | +0.001 (+0.2) |
| breadth | +0.002 (+0.3) | -0.002 (-0.1) | -0.001 (-0.1) | +0.001 (+0.1) | +0.000 (+0.1) | -0.000 (-0.0) |
| cluster_30d | +0.005 (+0.4) | +0.003 (+0.2) | -0.001 (+0.1) | +0.002 (+0.2) | +0.006 (+0.5) | +0.001 (+0.3) |
| sue | +0.003 (+0.3) | +0.005 (+0.3) | +0.007 (+0.5) | +0.001 (+0.2) | +0.005 (+0.4) | +0.012 (+1.0) |
| peer_sue | -0.006 (-0.6) | -0.008 (-0.7) | -0.007 (-1.1) | -0.005 (-1.2) | -0.005 (-0.7) | -0.007 (-1.4) |

### Signals from the consensus history alone: rank IC with the next surprise vs consensus (one row per target, last as-of 1-30 days before the report; ICs by report season)

Mean of per-season ICs across seeds; in brackets the mean t-stat of the pooled rank slope, clustered by security and season (date).

| signal | decomposed | aligned | null | dirty | crash | sparse |
|---|---|---|---|---|---|---|
| rev_4w | +0.229 (+6.7) | +0.235 (+6.5) | +0.179 (+4.2) | +0.118 (+3.6) | +0.240 (+6.2) | +0.101 (+3.4) |
| rev_13w | -0.008 (-0.1) | +0.015 (+0.3) | -0.082 (-1.7) | -0.111 (-2.3) | +0.047 (+0.8) | -0.008 (-0.2) |
| ind_rev_4w | +0.092 (+1.6) | +0.101 (+1.7) | +0.073 (+1.2) | +0.071 (+1.7) | +0.104 (+1.8) | +0.052 (+1.0) |
| firm_rev_4w | +0.151 (+4.6) | +0.156 (+5.1) | +0.113 (+2.9) | +0.007 (+0.3) | +0.160 (+4.7) | +0.049 (+1.8) |
| breadth | +0.156 (+4.7) | +0.152 (+4.8) | +0.139 (+3.8) | +0.131 (+4.1) | +0.143 (+4.6) | +0.065 (+2.1) |
| dispersion | -0.073 (-1.9) | -0.045 (-0.9) | -0.050 (-1.1) | -0.071 (-2.1) | -0.159 (-2.3) | -0.033 (-0.7) |
| coverage_chg | +0.002 (+0.2) | -0.016 (-0.6) | -0.007 (-0.4) | +0.004 (+0.3) | +0.004 (+0.3) | -0.002 (+0.0) |
| sue | -0.023 (-0.7) | -0.009 (-0.4) | -0.004 (-0.1) | -0.022 (-0.8) | +0.015 (+0.3) | -0.007 (-0.4) |
| peer_sue | +0.373 (+7.5) | +0.364 (+7.4) | +0.345 (+6.1) | +0.266 (+4.6) | +0.353 (+7.4) | +0.249 (+5.0) |

### Signals from the consensus history alone: rank IC with the return from the next close to the close one trading day after the report (last as-of where that trade was possible)

Mean of per-season ICs across seeds; in brackets the mean t-stat of the pooled rank slope, clustered by security and season (date).

| signal | decomposed | aligned | null | dirty | crash | sparse |
|---|---|---|---|---|---|---|
| rev_4w | +0.043 (+1.5) | +0.047 (+1.4) | +0.020 (+0.8) | +0.034 (+1.4) | +0.042 (+1.4) | +0.021 (+0.9) |
| rev_13w | -0.012 (-0.6) | -0.011 (-0.8) | -0.040 (-1.8) | -0.018 (-0.6) | +0.001 (+0.0) | -0.008 (-0.2) |
| ind_rev_4w | +0.029 (+1.0) | +0.022 (+0.8) | +0.010 (+0.4) | +0.012 (+0.1) | +0.029 (+0.9) | +0.022 (+0.9) |
| firm_rev_4w | +0.022 (+0.7) | +0.032 (+1.1) | +0.011 (+0.5) | +0.000 (+0.0) | +0.026 (+0.7) | +0.004 (-0.1) |
| breadth | +0.025 (+0.8) | +0.028 (+1.0) | +0.009 (+0.4) | +0.025 (+0.8) | +0.025 (+0.8) | +0.011 (+0.5) |
| dispersion | +0.012 (+0.3) | -0.009 (-0.4) | +0.002 (+0.1) | +0.015 (+0.4) | -0.008 (-0.2) | +0.011 (+0.3) |
| coverage_chg | -0.018 (-0.7) | +0.008 (+0.2) | +0.010 (+0.5) | -0.020 (-0.8) | -0.015 (-0.6) | -0.010 (-0.1) |
| sue | +0.004 (+0.1) | +0.001 (+0.1) | +0.010 (+0.5) | +0.003 (+0.1) | +0.019 (+0.6) | -0.000 (-0.0) |
| peer_sue | +0.114 (+3.0) | +0.108 (+2.9) | +0.104 (+2.7) | +0.095 (+2.4) | +0.111 (+2.9) | +0.089 (+2.4) |

### Signals from the consensus history alone: rank IC with the 21-day return minus the industry mean (as-of dates at least 21 days apart)

Mean of per-season ICs across seeds; in brackets the mean t-stat of the pooled rank slope, clustered by security and season (date).

| signal | decomposed | aligned | null | dirty | crash | sparse |
|---|---|---|---|---|---|---|
| rev_4w | +0.001 (+0.0) | +0.003 (+0.3) | -0.006 (-0.5) | +0.008 (+0.7) | +0.002 (+0.1) | +0.005 (+0.5) |
| rev_13w | -0.005 (-0.4) | +0.000 (+0.0) | -0.007 (-0.6) | -0.011 (-0.8) | -0.002 (-0.2) | +0.005 (+0.4) |
| ind_rev_4w | -0.002 (-1.2) | -0.003 (-0.5) | -0.002 (-0.1) | -0.005 (-0.7) | -0.002 (-0.6) | -0.005 (-1.3) |
| firm_rev_4w | +0.001 (+0.1) | +0.005 (+0.5) | -0.006 (-0.3) | +0.007 (+0.6) | +0.005 (+0.4) | +0.003 (+0.3) |
| breadth | +0.004 (+0.5) | +0.002 (+0.1) | -0.003 (-0.1) | +0.004 (+0.4) | +0.000 (+0.1) | +0.004 (+0.4) |
| dispersion | -0.009 (-0.7) | -0.007 (-0.5) | -0.005 (-0.4) | -0.004 (-0.3) | -0.010 (-0.8) | -0.005 (-0.3) |
| coverage_chg | +0.006 (+0.5) | +0.009 (+0.7) | +0.003 (+0.4) | +0.005 (+0.5) | +0.009 (+0.8) | +0.006 (+0.4) |
| sue | -0.000 (-0.1) | +0.003 (+0.2) | +0.007 (+0.5) | -0.001 (+0.0) | +0.002 (+0.1) | +0.012 (+0.9) |
| peer_sue | -0.005 (-1.1) | -0.006 (-1.5) | -0.006 (-1.3) | -0.004 (-0.7) | -0.004 (-0.7) | -0.005 (-0.9) |

### What each signal adds (engine): t-stats from one pooled regression of the next surprise's rank on ps_recency, ps_skill, rev_4w, sue, peer_sue (ranks within report season; clustered by security and season; mean across seeds)

| signal | decomposed | aligned | null | dirty | crash | sparse |
|---|---|---|---|---|---|---|
| ps_recency | +9.4 | +7.7 | +6.8 | +13.0 | +11.0 | +8.4 |
| ps_skill | +8.5 | +12.4 | +0.2 | +6.6 | +7.7 | +3.4 |
| rev_4w | +1.7 | +2.3 | +1.5 | -0.7 | +1.7 | +1.5 |
| sue | -1.2 | -1.4 | -1.0 | -1.0 | -0.1 | -0.5 |
| peer_sue | +5.7 | +5.2 | +4.3 | +3.4 | +5.5 | +4.8 |

### What each signal adds (engine): t-stats from one pooled regression of the next surprise's rank on ps_recency, ps_industry_skill, ps_firm_skill, rev_4w, sue, peer_sue (ranks within report season; clustered by security and season; mean across seeds)

| signal | decomposed | aligned | null | dirty | crash | sparse |
|---|---|---|---|---|---|---|
| ps_recency | +9.4 | +11.3 | +6.7 | +13.0 | +10.9 | +8.4 |
| ps_industry_skill | +3.4 | +5.6 | +0.8 | +3.2 | +3.7 | +1.6 |
| ps_firm_skill | +8.2 | +11.0 | -0.3 | +5.8 | +7.6 | +2.7 |
| rev_4w | +1.6 | +2.6 | +1.5 | -0.7 | +1.6 | +1.5 |
| sue | -1.3 | -1.3 | -1.0 | -1.1 | -0.1 | -0.5 |
| peer_sue | +5.8 | +5.1 | +4.3 | +3.4 | +5.6 | +4.8 |

### What each signal adds (consensus): t-stats from one pooled regression of the next surprise's rank on rev_4w, breadth, dispersion, sue, peer_sue (ranks within report season; clustered by security and season; mean across seeds)

| signal | decomposed | aligned | null | dirty | crash | sparse |
|---|---|---|---|---|---|---|
| rev_4w | +4.0 | +5.0 | +2.5 | +0.5 | +4.2 | +2.0 |
| breadth | -2.2 | -3.3 | -1.1 | +1.6 | -2.8 | -0.9 |
| dispersion | -1.2 | -0.6 | -1.0 | -1.9 | -2.0 | -0.7 |
| sue | -1.4 | -1.1 | -0.9 | -1.1 | -0.4 | -0.5 |
| peer_sue | +6.6 | +6.4 | +5.4 | +4.3 | +6.3 | +4.7 |

### Run size and time per simulated world (mean)

- estimate rows after cleaning: 153,114; scored (as-of, target) rows: 32,476
- prepare 3.0s, skill records 1.2s, backtest 29.6s over 145 weekly as-of dates
- scale test: 1,200 firms, 700 brokers, 1,307,446 estimate rows: prepare 8.1s, skill records 9.5s, 0.44s per as-of date (2,614 targets)
- with 4 worker processes: skill records 5.1s, 0.19s per as-of date; results identical to the serial run