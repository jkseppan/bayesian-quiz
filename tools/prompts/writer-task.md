# Writer task (common part)

You write questions for the Bayesian Quiz question bank. Your task message gives you a theme
label, an id prefix, how many questions to write and an angle.

Read first, in this order:
1. `tools/prompts/writer.md` — what makes a good question, the output format, the lessons from
   earlier batches. Follow it exactly.
2. `tools/prompts/environment.md` — how to run code and which hosts are reachable.
3. `bank/_work/existing.md` — what the bank already asks. Do not repeat these or close variants.

Then:
- Work in the scratch folder named in your task (create it). Downloads and scripts go there.
- Ids are `<prefix>-01`, `<prefix>-02`, … Use the theme label exactly as given.
- Write the JSON array to `bank/_work/drafts/<prefix>.json`.
- Choose each question's `distribution`: `lognormal` when the quantity is strictly positive and
  sensible guesses span more than about a factor of five, otherwise `normal`. `writer_sigma` is a
  "times or divide by" factor on a `lognormal` question.
- Dynamic questions: fetch script at `bank/fetch/<id>.py` (helper: `bank/fetch/quizfetch.py`),
  snapshot at `bank/fetch/snapshots/<id>.json`; run it from `bank/fetch/`.
- Every answer comes from code you ran or a source you opened in this session. Re-run each
  `evidence` snippet once at the end and compare with `answer`.
- Disk and time: no installs above about 500 MB (the Linux `torch` wheel from PyPI pulls in
  gigabytes of NVIDIA packages: avoid it; `keras` with `jax`, or plain arithmetic, is enough for
  model sizes). No job longer than about 5 minutes.
- Taste: imagine reading the question aloud to 50 data people with a beer in hand. Would they
  lean forward and argue about the number? If the honest reaction is "who cares" or "no idea,
  could be anything", replace it. Prefer questions where a good reasoner has a real edge and
  the reveal teaches something they will repeat the next day.
- Aim for the stated number of *good* questions; if you only find fewer, write fewer.
- Finish with `uv run -q --python 3.14 tools/bank.py validate bank/_work/drafts/<prefix>.json`
  (from the repository root) and fix what it reports.
- Your final reply: at most six lines — how many questions, how many dynamic, and anything the
  organiser must know. No list of the questions.
