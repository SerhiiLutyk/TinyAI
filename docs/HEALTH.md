# System health score

The dashboard shows a 0–100 score computed **locally and deterministically** —
never by the LLM. The implementation lives in
`src/tidyai/system/health.py`; the weights below are part of the public
contract.

| Component | Weight | Rule |
|---|---:|---|
| Free disk space | 30 | Minimum free fraction across fixed volumes: ≥25 % → 30, ≥15 % → 24, ≥10 % → 18, ≥5 % → 10, otherwise 2 |
| RAM pressure | 20 | Used RAM: ≤50 % → 20, ≤70 % → 16, ≤85 % → 10, ≤95 % → 4, otherwise 0 |
| Startup count | 20 | ≤5 → 20, ≤10 → 16, ≤15 → 10, ≤20 → 5, otherwise 0 |
| Junk accumulated | 20 | Junk ÷ total disk capacity: <1 % → 20, <3 % → 15, <5 % → 10, <10 % → 5, otherwise 0. No scan yet → 15 (neutral) |
| SMART | 10 | All disks OK → 10, unknown → 7, warning → 4, failing → 0 |

Bands: **Excellent** ≥ 85, **Good** ≥ 70, **Fair** ≥ 45, otherwise **Poor**.

A failing SMART prediction caps the final score at 40, regardless of the other
components. Unknown data is deliberately neutral rather than perfect.

## Examples

| Scenario | Score |
|---|---:|
| 40 % free, 40 % RAM, 3 startups, no junk, SMART OK | 100 |
| 3 % free, otherwise healthy | 72 |
| 97 % RAM, 25 startups, otherwise healthy | 60 |
| Failing disk, otherwise perfect | 40 (capped) |
