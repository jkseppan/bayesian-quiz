# Points lost to the input format

Log-normal answers are scored on the log scale: points = 100 exp(-CRPS_log/ln(Scale)), and Scale is a factor.

Loss is relative to reporting the belief itself. Pass: log-normal format under 1%.

| Question | Typed | Scale | Ideal points | Loss % | App's points at the answer | Independent points | Pass |
|---|---|---:|---:|---:|---:|---:|---|
| Lamps in a village | 350 x/ 1.8 | 3 | 74.91 | -0.053 | 85.369 | 85.369 | yes |
| Bolts in a footbridge | 4600 x/ 2.4 | 5 | 75.43 | 0.032 | 75.139 | 75.139 | yes |
| Books in a town library | 71000 x/ 1.6 | 2 | 71.66 | 0.192 | 64.919 | 64.919 | yes |
| Yearly riders of a tram line | 1400000 x/ 2.9 | 10 | 78.01 | -0.010 | 88.540 | 88.540 | yes |
| Bricks in a city district | 290000000 x/ 4.4 | 20 | 76.85 | -0.013 | 81.265 | 81.265 | yes |
| Grains in a silo | 63000000000 x/ 3.5 | 10 | 75.18 | 0.005 | 64.039 | 64.039 | yes |
| Messages sent by a firm in a year | 19000000 x/ 6.1 | 30 | 75.51 | -0.008 | 87.478 | 87.478 | yes |
| Bees in a valley | 830000 x/ 2.5 | 5 | 73.45 | -0.032 | 76.482 | 76.482 | yes |
| Cost of a tunnel | 260000000 x/ 2.0 | 5 | 79.09 | -0.007 | 86.925 | 86.925 | yes |
| Visits to a web archive | 4700000000 x/ 2.4 | 5 | 74.72 | -0.020 | 83.806 | 83.806 | yes |

10 of 10 pass. Largest gap between the app's points and the independent points: 6.1e-06.

Scale is the ratio of the ends of the belief's 68% range (the square of the player's factor), rounded to a ladder of round factors. Unrounded, that gives an honest player about 75 points on any question; rounding spreads this a little.

Points are 100 exp(-CRPS_log/ln(Scale)), which is not itself a proper score, so reporting the belief is not exactly optimal and a small negative loss is possible.

## The organiser's case

Answer 2300, Scale 10.

| Typed | Independent points | App's points |
|---|---:|---:|
| 1 x/ 1.1 | 3.55 | 3.55 |
| 23000 x/ 3 | 47.85 | 47.85 |

## Against answering the same questions in normal mode

Normal questions are still scored in the question's own units, so the points of the two modes are no longer on one scale. The two normal losses below are measured under the normal rule, against the ideal report under that rule, with a Scale in natural units that gives it 75 points. They say what a mean and sd cost within normal mode; do not subtract them from the losses above.

Mean CRPS is a proper score. Its excess over reporting the belief itself is a percentage of that mode's own ideal, so the log-scale column says how much the typed answer loses under the rule now in force, and is not comparable with the normal column either. The like-for-like comparison of the formats is between the two natural-unit columns. It cannot be made on the log scale: a normal puts some probability at or below zero, where the logarithm does not exist, and its CRPS_log is infinite.

| Question | Log-normal format, log-scale excess CRPS % | Log-normal format, natural-unit excess CRPS % | Natural normal, natural-unit excess CRPS % | Natural normal, points loss % | Best normal, points loss % | Best log-normal, points loss % |
|---|---:|---:|---:|---:|---:|---:|
| Lamps in a village | 0.03 | 0.02 | 2.9 | 0.10 | -0.40 | -0.18 |
| Bolts in a footbridge | 0.01 | 0.00 | 5.0 | 0.22 | -0.67 | -0.16 |
| Books in a town library | 0.08 | 0.08 | 1.7 | 0.04 | -0.29 | -0.27 |
| Yearly riders of a tram line | 0.05 | 0.06 | 6.6 | 0.34 | -0.99 | -0.11 |
| Bricks in a city district | 0.01 | 0.00 | 8.2 | 0.50 | -1.77 | -0.13 |
| Grains in a silo | 0.00 | 0.00 | 7.5 | 0.42 | -1.28 | -0.17 |
| Messages sent by a firm in a year | 0.01 | 0.01 | 8.1 | 0.47 | -2.57 | -0.16 |
| Bees in a valley | 0.06 | 0.17 | 4.2 | -0.09 | -1.08 | -0.27 |
| Cost of a tunnel | 0.24 | 0.42 | 5.2 | 0.08 | -0.90 | -0.10 |
| Visits to a web archive | 0.18 | 0.16 | 4.0 | 0.16 | -0.54 | -0.22 |

The last column is measured under the log-scale rule.

- Lamps in a village: Lognormal. Easy to picture; within a factor of 2. 68% range 190 to 633, a ratio of 3.3. Scale 3; in normal mode 410 lamps.
- Bolts in a footbridge: Lognormal. Rough count per metre times a length. 68% range 1.96e+03 to 1.09e+04, a ratio of 5.6. Scale 5; in normal mode 8320 bolts.
- Books in a town library: Lognormal. Knows a similar library; the tightest belief. 68% range 4.58e+04 to 1.11e+05, a ratio of 2.4. Scale 2; in normal mode 60100 books.
- Yearly riders of a tram line: Lognormal. Daily riders times days, both uncertain; median rounds badly (1.447). 68% range 4.95e+05 to 4.23e+06, a ratio of 8.5. Scale 10; in normal mode 3.49e+06 riders.
- Bricks in a city district: Lognormal. A chain of guesses, each off by a factor. 68% range 6.48e+07 to 1.26e+09, a ratio of 19.5. Scale 20; in normal mode 1.14e+09 bricks.
- Grains in a silo: Lognormal. Volume over grain volume, with cubed length errors. 68% range 1.83e+10 to 2.2e+11, a ratio of 12.0. Scale 10; in normal mode 1.9e+11 grains.
- Messages sent by a firm in a year: Lognormal. Order of magnitude only; the widest belief. 68% range 3.19e+06 to 1.18e+08, a ratio of 37.1. Scale 30; in normal mode 1.11e+08 messages.
- Bees in a valley: Heavier tails: usually trusts hives times bees per hive, but gives 18% to having the hive count badly wrong, in either direction. 68% range 3.35e+05 to 2.06e+06, a ratio of 6.2. Scale 5; in normal mode 1.67e+06 bees.
- Cost of a tunnel: Skewed right in log space: a planned cost, with 28% on a serious overrun. 68% range 1.37e+08 to 5.54e+08, a ratio of 4.0. Scale 5; in normal mode 3.97e+08 euros.
- Visits to a web archive: Skewed left in log space: most weight on current traffic, 25% on the count covering a shorter period. 68% range 1.86e+09 to 1.07e+10, a ratio of 5.7. Scale 5; in normal mode 8.17e+09 visits.
