# Points lost to the input format

Loss is relative to reporting the belief itself. Pass: new format under 1%.

| Question | Typed | Ideal points | New format loss % | Best normal loss % | Natural normal loss % | Pass |
|---|---|---:|---:|---:|---:|---|
| Lamps in a village | 350 x/ 1.8 | 75.02 | -0.033 | -0.40 | 0.10 | yes |
| Bolts in a footbridge | 4600 x/ 2.4 | 75.00 | 0.048 | -0.67 | 0.22 | yes |
| Books in a town library | 71000 x/ 1.6 | 75.01 | 0.165 | -0.29 | 0.04 | yes |
| Yearly riders of a tram line | 1400000 x/ 2.9 | 74.98 | -0.327 | -0.99 | 0.34 | yes |
| Bricks in a city district | 290000000 x/ 4.4 | 75.06 | 0.024 | -1.77 | 0.50 | yes |
| Grains in a silo | 63000000000 x/ 3.5 | 75.02 | -0.041 | -1.28 | 0.42 | yes |
| Messages sent by a firm in a year | 19000000 x/ 6.1 | 75.03 | -0.239 | -2.57 | 0.47 | yes |
| Bees in a valley | 830000 x/ 2.5 | 75.02 | -0.222 | -1.08 | -0.09 | yes |
| Cost of a tunnel | 260000000 x/ 2.0 | 75.00 | -0.498 | -0.90 | 0.08 | yes |
| Visits to a web archive | 4700000000 x/ 2.4 | 74.99 | 0.354 | -0.54 | 0.16 | yes |

10 of 10 pass. Largest gap between the app's points and the independent points: 1.9e-05.

Points are 100 exp(-CRPS/Scale), which is not itself a proper score, so reporting the belief is not exactly optimal and a small negative loss is possible. The best normal beats the ideal reporter for this reason, and the natural normal passes the 1% mark too: the mark does not show that the new format is better than the old.

Mean CRPS is a proper score and does tell the formats apart. Excess over reporting the belief itself:

| Question | New format, excess CRPS % | Natural normal, excess CRPS % | Best lognormal, points loss % |
|---|---:|---:|---:|
| Lamps in a village | 0.02 | 2.9 | -0.64 |
| Bolts in a footbridge | 0.00 | 5.0 | -1.07 |
| Books in a town library | 0.08 | 1.7 | -0.43 |
| Yearly riders of a tram line | 0.06 | 6.6 | -1.52 |
| Bricks in a city district | 0.00 | 8.2 | -2.48 |
| Grains in a silo | 0.00 | 7.5 | -1.89 |
| Messages sent by a firm in a year | 0.01 | 8.1 | -3.37 |
| Bees in a valley | 0.17 | 4.2 | -1.44 |
| Cost of a tunnel | 0.42 | 5.2 | -1.26 |
| Visits to a web archive | 0.16 | 4.0 | -0.82 |

- Lamps in a village: Lognormal. Easy to picture; within a factor of 2. Scale 410 lamps.
- Bolts in a footbridge: Lognormal. Rough count per metre times a length. Scale 8320 bolts.
- Books in a town library: Lognormal. Knows a similar library; the tightest belief. Scale 60100 books.
- Yearly riders of a tram line: Lognormal. Daily riders times days, both uncertain; median rounds badly (1.447). Scale 3.49e+06 riders.
- Bricks in a city district: Lognormal. A chain of guesses, each off by a factor. Scale 1.14e+09 bricks.
- Grains in a silo: Lognormal. Volume over grain volume, with cubed length errors. Scale 1.9e+11 grains.
- Messages sent by a firm in a year: Lognormal. Order of magnitude only; the widest belief. Scale 1.11e+08 messages.
- Bees in a valley: Heavier tails: usually trusts hives times bees per hive, but gives 18% to having the hive count badly wrong, in either direction. Scale 1.67e+06 bees.
- Cost of a tunnel: Skewed right in log space: a planned cost, with 28% on a serious overrun. Scale 3.97e+08 euros.
- Visits to a web archive: Skewed left in log space: most weight on current traffic, 25% on the count covering a shorter period. Scale 8.17e+09 visits.
