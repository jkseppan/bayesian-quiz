# Held-out acceptance checks

These checks were written from the brief and the interface contract by agents that never saw
the implementation, and were kept away from the builders until the build passed. They are not
part of `pytest tests/` and CI does not run them. The browser checks are in `browser/`.

Run every command from the root of the repo. H is this directory:

    H=checks/heldout; export QUIZMASTER_PASS=test

| Check | Verifies | Command | Runtime |
|---|---|---|---|
| CRPS | `crps_lognormal` on 200 sets, `crps_estimate` on those within the factor limit, `crps_normal` on 30 sets, all to 1e-9 (absolute when the reference is below 1) | `uv run --python 3.14 pytest $H/test_crps_reference.py -q -p no:cacheprovider` | 3 s |
| Input format | Typed strings posted to the real app lose under 1% of points on ten questions; app points match independent points; accepted and rejected input as in the contract | `uv run --python 3.14 --with numpy --with scipy pytest $H/test_format_loss.py -q -p no:cacheprovider` | 10 s |
| Input format, table only | Prints the table and writes `format_loss_report.md`; exit code 1 if any question fails | `uv run --python 3.14 $H/format_loss.py` | 10 s |
| Regenerate references | Two numerical formulations must agree to 1e-25; rewrites both JSON files identically | `uv run --python 3.14 $H/gen_crps_reference.py` | 80 s |

`format_loss.py` imports the app from `src/` under the current directory, or under `$BQ_REPO`.
Run the checks serially: the two format-loss commands write the same report file.

The 1% mark on points catches a misread factor or median, but the old normal format passes it
too. Only the excess mean CRPS in the report separates the two formats.
