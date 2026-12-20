# Person 2 experiment: deadline snapshot

Snapshot date: 20 December 2026. Source: `results/person2-reduced10-final-2026-12-16`.

## Progress

- Planned design: 10 repositories × 3 approaches (A1, A2, A3) × 3 repetitions = 90 run cells.
- 56 run records are saved with terminal status `success`; 34 planned cells are not complete.
- Six repositories have all nine cells complete, giving a balanced analysis set of 54 runs (18 per approach).
- `CleverTap/supertest-maven-plugin` has two saved runs; its A3/run 1 repeatedly stops on Gemini 503 high-demand or network errors. The other three repositories have not started: `artipie/cargo-adapter`, `artipie/npm-proxy-adapter`, and `antkorwin/xsync`.

## Balanced subset: descriptive results

| Approach | Runs | Successful records | Mean elapsed seconds | Median elapsed seconds | Mean LLM calls |
|---|---:|---:|---:|---:|---:|
| A1 | 18 | 18 | 386.50 | 281.87 | 1.50 |
| A2 | 18 | 18 | 245.40 | 234.52 | 1.22 |
| A3 | 18 | 18 | 789.50 | 452.42 | 4.11 |

The elapsed-time and call-count values are descriptive summaries of the saved runs. They do not establish statistical significance or general performance across Java repositories.

## Deadline recommendation and limitation

Stop retrying the blocked run while Gemini returns 503/network errors; repeated command launches have not advanced the completed count and have consumed API quota. Preserve the raw results and checkpoint. If the deadline requires a report now, use the 54-run balanced subset as an explicitly **exploratory, incomplete-cohort** analysis and disclose that the ten-repository plan is unfinished. The subset consists of the six repositories completed first, so it is completion-order selected and may not represent the original ten-repository cohort. Keep the two CleverTap runs as supplementary partial results, not in the balanced A1/A2/A3 comparison. Do not claim that the planned 90-run experiment is complete.

The full 90-run target still has 34 incomplete cells: seven remaining cells for CleverTap and 27 cells across the three not-yet-started repositories.
