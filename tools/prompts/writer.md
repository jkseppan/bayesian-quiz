# Question writer guide — Bayesian Quiz bank

## The quiz
A live pub quiz at PyData Helsinki: about 50 data scientists, ML engineers, statisticians and
data engineers in a room in Helsinki, Finland. Next event: 19 January 2027. A question is shown on
a projector. Players have 30 seconds to answer on their phone. On a *normal* question they give a
mean μ (their estimate) and a standard deviation σ (their uncertainty): "35 ± 5". On a *lognormal*
question they give a best guess and a "times or divide by" factor: "5000 ×÷ 3" means probably
between 5000 / 3 and 5000 × 3. Scoring uses CRPS: `points = 100 * exp(-CRPS / Scale)`, on the log
scale for lognormal questions, where ten times too high costs the same as ten times too low. Being
close scores well; honest uncertainty scores well; overconfidence is punished. The host reads a fun
fact after the reveal.

Players are asked not to use phones to look things up or ask an AI.

## What makes a good question
1. **One definitive number** that a stranger can reproduce from a primary source or by running
   code. If you cannot say exactly where the number comes from and how to read it off, drop the
   question.
2. **Estimable, not recallable.** Best: nobody in the room knows it, but a thoughtful person can
   reason towards it by anchoring on things they do know, and the truth is a little surprising.
   Bad: "which year was X released" trivia that you either know or don't, and anything a phone
   search answers in five seconds. Aim for mostly reasoning questions, plus some where real domain
   knowledge gives an edge.
3. **Pedant-proof wording.** Someone in the room *will* argue. Pin down what is counted, which
   version / edition / date, according to whom, inclusive or exclusive, the unit, the rounding.
   Useful phrases: "according to the official documentation of Python 3.14", "in the file X of
   release Y", "as returned by `len(...)`", "as of 1 January 2026", "one-sided", "to the nearest
   whole number". If the definition needs more than one sentence, put the background in `intro`
   (shown before the timer starts) and keep `question` short.
4. **Readable in about 8 seconds.** `question` at most 160 characters ideally, never more than
   220. `intro` is optional, at most 350 characters.
5. **Has the distribution that fits.** Choose `lognormal` when the quantity is strictly positive
   and the sensible guesses in the room span more than about a factor of five (one says 2000,
   another 50 000): counts, sizes, speeds, money. Choose `normal` for everything else: percentages,
   years, ages, temperatures, anything that can be zero or negative, anything people know to within
   a factor of two. If even a well-informed player would be unsure by more than a factor of about
   30, there is no way in: reframe as a ratio, a percentage or a per-capita figure. Avoid answers
   that everyone will get exactly right (small famous integers).
6. **Fun.** There must be a "huh!" in the factoid: 1 to 3 sentences that add something beyond
   restating the answer. Every claim in the factoid must be true and come from a source you opened
   (cite it in `source` or `notes`).
7. **Variety.** Within your batch vary the units, the magnitudes (some answers below 1, some
   percentages, some thousands, some logarithms) and the kind of reasoning needed. No two
   questions that are the same template with a different noun. At most 2 questions about any one
   library, dataset or object.
8. **Time.** Prefer stable facts. If the answer changes over time (growing counts, "latest
   version", ages), either pin a date or version in the wording, or make it a *dynamic* question
   worded with "today" and supply a fetch script (see below). About 10–15% dynamic is welcome,
   more if your theme is naturally live.
9. No politics, nothing offensive, nothing about private individuals. English. Metric units.
10. **Never rely on memory for an answer.** Your memory is fallible and out of date (today is
    25 December 2026 or later). Every answer and every factoid claim must be read from a source
    you opened in this session, or computed by code you ran in this session. Record how in
    `evidence`. If a source cannot be opened, do not use the question.

Markup allowed in `question`, `intro`, `factoid`: `*italic*`, `` `code` ``, `<br>` (line break),
`\*` for a literal asterisk. Nothing else.

## Output format
Write ONE JSON file (path given in your task): a JSON array of objects, each:

```json
{
  "id": "py-01",
  "theme": "Python",
  "question": "…",
  "intro": "",
  "distribution": "normal",
  "answer": 123.4,
  "unit": "years",
  "factoid": "…",
  "method": "source",
  "source": "https://… (the exact URL you opened; for computation: 'computation')",
  "evidence": "the exact quote, table cell or the code that yields the number, at most 400 characters",
  "tolerance": 0.0,
  "writer_sigma": 12.0,
  "kind": "reasoning",
  "dynamic": false,
  "as_of": null,
  "notes": "which pedant objections you considered and how the wording blocks them"
}
```

- `distribution`: `"normal"` or `"lognormal"` (rule 5). A lognormal question needs `answer` > 0.
- `answer`: a plain number in the stated `unit`. `unit` is short (shown next to the number).
- `method`: `"source"` (read from a document or data file) or `"computation"` (code you ran).
- `tolerance`: the absolute difference within which an independent checker's number should count
  as the same answer (0 for exact counts; some slack for measured or rounded quantities). It is
  in the unit of the answer on lognormal questions too, not a factor.
- `writer_sigma`: your honest guess of the 1σ uncertainty a *well-informed* player in that room
  would have, in the same unit as the answer. On a lognormal question it is that player's "times
  or divide by" factor instead, greater than 1 and usually 2 to 10. For example, "How many
  transistors did the Intel 4004 have?" with `"distribution": "lognormal"`, `"answer": 2300`,
  `"unit": "transistors"` and `"writer_sigma": 3` says: such a player's guess is within a factor
  of 3 of the truth, about 770 to 6900, two times out of three.
- `kind`: `"reasoning"` (Fermi / derivable), `"knowledge"` (domain knowledge helps a lot) or
  `"surprise"` (intuition is usually far off).
- `dynamic`: true if the answer changes over time and the question says "today". Then `as_of` is
  the date (YYYY-MM-DD) you read the value, and you must write a fetch script.

## Fetch scripts (dynamic questions only)
Write `fetch/<id>.py` in the bank folder, using the helper `fetch/quizfetch.py` (read its
docstring). The script defines `URLS` and `answer(get, today)` and ends with `run(URLS, answer)`.
Standard library only. For answers that depend only on the date, `URLS = {}` and compute from
`today`. Then run it once with `--save fetch/snapshots/<id>.json`, check that
`--replay fetch/snapshots/<id>.json` prints the same number, and use that number as `answer`.
Keep the fetched response small where the API allows (snapshots store the whole response).

## An independent checker will try to break each question
A separate agent gets only your `question`, `intro` and `unit` and must reproduce the number from
a primary source it finds itself, without seeing your answer or source. It will also report any
ambiguity it can find. Write so that it cannot arrive at a different defensible number.

## Lessons from the first batches (read these too)
- **The question must stand alone.** The intro slide is gone when the timer starts: no "that
  limit", "this dataset" or "the file above" in `question`. Repeat the few words needed.
- **Keep numbers in a comfortable range.** Players type both numbers against the clock and
  results are shown with one decimal. Choose the unit so that a well-informed player's sigma on a
  normal question is at least about 1: percent instead of a fraction, "100 × r" for a
  correlation, nanoseconds instead of microseconds, thousands instead of 0.98 million. Avoid
  negative answers unless the sign is the point of the question. On a lognormal question it is
  the best guess that must be easy to type: a unit that gives 1 to a few million ("million parameters", not 175000000000).
- **Powers of ten:** when guesses span orders of magnitude, ask for the number itself as a
  lognormal question. Ask for the exponent only when the number is too big to type in any sensible
  unit (atoms in a star, possible chess games); that is a normal question about x. Word
  it "Answer as a power of ten, 10^x (x can be fractional). What is x?" and use the unit `x in 10^x`. Never write "(no unit)": name what is counted.
- "How many times as large as", never "times larger than" (a pedant reads that as ratio − 1).
- Name the exact artefact when several exist: which wheel (regular or free-threaded), which
  tag, which file, default interpreter start-up, which column. Say "first file uploaded in
  2022", not "released in 2022". If your count depends on a convention, state the convention.
- An intro may give the player an anchor (a related number), but every number in it will be
  checked too.
- **Shape variety across the whole bank.** The bank already has many questions of the shapes
  "in dataset X, what is statistic Y" and "how many X does library Y have". Use each shape at
  most three times per batch. Other shapes: a ratio of two things people have a feel for, a
  share, a rate (per second, per person, per line), a break-even point, a "how long until", a
  size or a speed, a count the room would bet on wrongly, a comparison across decades.
- Your task names the id prefix and the theme label to use, lists what the bank already asks
  (do not repeat those), and names your scratch folder.
- Before you finish, run
  `uv run -q --python 3.14 tools/bank.py validate <your file>` from the repository root and fix
  everything it reports.
