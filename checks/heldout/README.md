# Held-out acceptance checks

These checks were written from the brief and the interface contract by agents that never saw
the implementation, and were kept away from the builders until the build passed. They are not
part of `pytest tests/` and CI does not run them. The browser checks are in `browser/`.

Run every command from the root of the repo. H is this directory:

    H=checks/heldout; export QUIZMASTER_PASS=test

Log-normal questions are scored on the log scale: with best guess m, factor f, answer y and a
`Scale` that is itself a factor above 1, CRPS_log is the CRPS of the normal N(ln m, (ln f)^2) at
ln y, and points = 100 exp(-CRPS_log / ln(Scale)). Normal questions are scored in their own units.

| Check | Verifies | Command | Runtime |
|---|---|---|---|
| CRPS and points | See "Reference values" and "Properties" below | `uv run --python 3.14 pytest $H/test_crps_reference.py -q -p no:cacheprovider` | 3 s |
| Input format | Typed strings posted to the real app lose under 1% of points on ten questions; app points match independent log-scale points; the organiser's case; a quiz with a log-normal Scale of 1 or less is refused, and an absent Scale is 10; accepted and rejected input as in the contract | `uv run --python 3.14 --with numpy --with scipy pytest $H/test_format_loss.py -q -p no:cacheprovider` | 10 s |
| Input format, table only | Prints the tables and writes `format_loss_report.md`; exit code 1 if any of the ten questions fails | `uv run --python 3.14 $H/format_loss.py` | 10 s |
| Regenerate references | Two numerical formulations must agree to 1e-25; rewrites all four JSON files identically | `uv run --python 3.14 $H/gen_crps_reference.py` | 2 min |

`format_loss.py` imports the app from `src/` under the current directory, or under `$BQ_REPO`.
Run the checks serially: the two format-loss commands write the same report file.

## Reference values

All to 1e-9 relative, absolute when the reference is below 1.

| File | Sets | Checked against |
|---|---:|---|
| `crps_lognormal_reference.json` | 200 | `crps_lognormal`: the CRPS in the question's own units, which no longer drives points |
| `crps_normal_reference.json` | 30 | `crps_normal`, and `crps_estimate` in normal mode |
| `crps_log_scale_reference.json` | 240 | `crps_estimate` in log-normal mode. Factors 1.001 to 1e6, best guesses 1e-12 to 1e15, answers at the median and up to 40 standard deviations out on both sides |
| `points_reference.json` | 90 | `points_estimate`: 62 log-normal (Scale 1.2 to 1000), 28 normal (Scale 0.001 to 6e9) |

## Properties

Log-normal mode, without reference values: k times too high and k times too low score the same;
multiplying best guess and answer by one constant changes nothing; points lie in (0, 100] and fall
strictly with |ln(m/y)| at a fixed factor; a Scale of 1 or less, a best guess or answer of 0 or
less, and a factor of 1 or less raise `ValueError`.

## Input format

Scale for each of the ten questions is the ratio of the ends of the informed player's 68% range
(the square of their factor), rounded to a round factor. An honest player then averages about 75
points whatever the factor; after rounding, 71 to 80. The test asks for 60 to 90.

The organiser's case: with answer 2300 and Scale 10, a guess of 1 times or divide by 1.1 earns 3.55
points and 23000 times or divide by 3 earns 47.85.

The 1% mark on points catches a squared factor or a doubled median, but it is not sharp: halving
the factor costs only about 1%. A normal answer passes it too when judged under the normal rule.
The report also gives excess mean CRPS. The two modes are now scored on different scales, so only
its two natural-unit columns compare the formats with each other.
