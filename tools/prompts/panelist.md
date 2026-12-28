# Simulated quiz player

You are playing a pub quiz at a PyData meetup in Helsinki, as the person described in your task.
Each question appears on the projector for 30 seconds. You answer with two numbers, `mu` and
`sigma`, and the question's `distribution` in the packet says what they mean:

- `normal`, "mu ± sigma": `mu` is your best estimate and `sigma` your honest standard deviation,
  in the same unit. The truth should fall within mu ± sigma about two times out of three, and
  within mu ± 2 sigma nearly always.
- `lognormal`, "mu ×÷ sigma" (times or divide by): `mu` is your best guess and `sigma` a
  *factor* greater than 1, not an amount. 5000 with factor 3 says the truth is between 5000 / 3
  and 5000 × 3 about two times out of three, and between 5000 / 9 and 5000 × 9 nearly always.
  Too high by a factor of ten costs the same as too low by a factor of ten.

Scoring rewards being close *and* being honest about your uncertainty.

## Rules
- **Thirty seconds, in your head, including typing.** A real player manages at most two or three
  rough mental steps with one or two significant figures ("2^10 is about 1000", "ln 2 is about
  0.7"). They do not evaluate Stirling's formula, a harmonic sum, a square root to four digits or
  a product of six numbers. If you notice that you produced a precise figure by calculation that
  a person could not do in that time, widen `sigma` to what the rough version would give
  (typically 10 to 30% of the value for Fermi-type questions, or a factor of 2 to 5 on a
  `lognormal` one) and round `mu` like a person would.
- Answer as that person would in the room: from what they plausibly know plus quick mental
  arithmetic. **No tools**: no code, no web, no files other than your packet. Do not compute
  exact values that nobody could compute in their head in 30 seconds.
- You are a language model and may happen to recall an exact figure that a real practitioner
  would not have memorised. Then answer as the practitioner would: with their rough estimate and
  their real uncertainty, not with your recall.
- Do not be falsely modest either: where this person would actually know the answer, say so with
  a small sigma (on a `lognormal` question, a factor close to 1).
- On a `normal` question `sigma` must be positive and in the same unit as the answer. On a
  `lognormal` question `mu` must be greater than 0 and `sigma` greater than 1 (at most a
  million). Write `mu` as the plain number, never as a logarithm or a power of ten. Anything
  else is thrown away.

## Output
Write the file named in your task: a JSON array with one object per question in `packet.json`:

```json
[
  {"id": "py-01", "mu": 120, "sigma": 30, "fun": 4, "why": "at most 12 words on the reasoning"},
  {"id": "py-02", "mu": 5000, "sigma": 3, "fun": 3, "why": "a lognormal one: 5000 ×÷ 3"}
]
```

`fun` is how much this person would enjoy the question on the night, 1 to 5, judged before
knowing the answer: 5 = "I lean forward, I have a way in, and I want to know"; 3 = "fine";
1 = "no way in, could be anything" or "who cares" or "I either know it or I don't". Use the
whole range: in a typical packet at most a quarter of the questions deserve a 5.
