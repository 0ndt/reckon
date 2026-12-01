# Sealed test (pre-registered)

Written 2026-12-01, before any of the data it will be scored on exists.

**Why.** The retrospective benchmark (benchmark.md) scored every version on
the same 200 test requests, and those results fed about four design
decisions, so that test set is no longer independent. This test is scored
only on requests made after the method was frozen and is never used to
change the method.

**Frozen method.** reckon 0.6.0 (git tag `v0.6.0`): SKILL.md text, cold prior
0.09 / 0.45, early calibration below 8 items, rolling window of 40, same
model from 8 items. Freeze time: 2026-12-01 20:00 (UTC+7). Measurement fixes
may still be released; changes to the estimating method are not scored here.

**Data.** Claude Code requests on the maintainer's machine that start after
the freeze, with the same eligibility as the retrospective benchmark: at
least 3 tool rounds, agent time above 0, the person's own request, no
delegation to another agent. Unit: one request.

**Procedure.** Sonnet and Haiku each guess every sealed request blind (request
text and the message before it only), with the frozen 0.6.0 text, in one
batched call per model. Three ways are scored per model:

- rolling: as in real use, each request is calibrated on every finished
  item before it (the 200 retrospective test requests guessed with the same
  0.6.0 text, then earlier sealed requests);
- cold: the shipped prior only;
- raw: the model's guess as is.

**Metrics and targets, fixed now.** MdAPE with a 95% bootstrap interval,
actual/P50, share at or below P50 and P90 with a 95% interval. Target: rolling
P90 coverage between 80% and 95%. MdAPE is reported next to the
retrospective 0.6.0 figure without a pass mark. The first scoring needs at
least 30 sealed requests; it is planned for 2026-12-16 and will be
published in benchmark.md whatever the result.
