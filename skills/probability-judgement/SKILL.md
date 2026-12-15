---
name: probability-judgement
description: Standard procedure for any "how likely is it" question. Use whenever a report or an answer gives a probability or a risk.
---

# Probability judgement

## 1. Procedure

1. List the dimensions the answer depends on. They must not overlap: the possible cases of one question are cases inside one dimension, and their likelihoods add up to 1.
2. Research every dimension. Two pages that repeat one original source count as one source. Prefer cases from the last two years.
3. Score each dimension twice: how much it matters, and how good the information is. The weight comes from both.
4. Combine the dimensions into a judgement on the key unknown, then into the user's own situation.
5. Give the final probability with a confidence, and say for each dimension whether it raises or lowers it.

## 2. Report

Conclusion first, then the dimension table, one table per dimension with its sources, and the source list. `python3 tenthlegion/dispatch/probability.py check <report>` must pass.
