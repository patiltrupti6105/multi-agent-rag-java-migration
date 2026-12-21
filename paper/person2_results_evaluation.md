# Person 2: Results and Evaluation

## Scope and design

The team approved a six-repository analysis scope. Each of the six repositories has one completed run for each approach (A1, A2, and A3) at repetitions 1, 2, and 3. The primary analysis therefore contains 54 balanced run records, with 18 runs per approach.

The selected repositories are Addicticks/jTextTime, cloudspannerecosystem/pgadapter, coenvl/jSAM, confluentinc/castle, Contargo/intermodal-domain, and dianpoint/summer. All six are classified `too_easy` by the free-fix screening signal. Their screening records show Java 8 evidence, the project-size requirements met, the JDK 17 baseline build passed, and external-service review passed. The approved six-repository result is a convenience subset of the larger reduced cohort, not a random sample.

The configured experiment uses `gemini-3.8-flash`, a 3,000-token knowledge budget, four maximum migration attempts, and Maven `clean test`. Experiment metadata records Windows 11 and CPython 3.13.1. The run-level analysis uses terminal status, validation status, elapsed time, Maven execution time, LLM-call count, and token counts where available. Missing token counts are not treated as zero.

## Results

| Approach | Runs | Recorded success | Validation pass | Mean elapsed (s) | Median elapsed (s) | Range elapsed (s) | Mean Maven time (s) | Mean LLM calls | Mean total tokens when recorded (n) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| A1 | 18 | 18/18 | 18/18 | 386.48 | 262.82 | 78.46–1,762.22 | 62.63 | 1.50 | 38,826 (14) |
| A2 | 18 | 18/18 | 18/18 | 245.40 | 221.44 | 57.17–443.57 | 52.42 | 1.22 | 34,249 (15) |
| A3 | 18 | 18/18 | 18/18 | 789.47 | 435.93 | 130.70–3,826.88 | 65.32 | 4.11 | 72,316 (12) |

![Elapsed-time and LLM-call distributions for the six-repository balanced subset](figures/person2_runtime_and_calls.png)

*Figure 1. Each point is one run; boxes show the median and interquartile range. Runtime is shown on a logarithmic scale because of the long upper tail.*

All 54 included rows have terminal status `success` and validation status `success`. Each row records `pom.xml` as the changed file. Total-token usage is missing for 4 A1 rows, 3 A2 rows, and 6 A3 rows. Token means therefore use 14, 15, and 12 rows, respectively; Maven-time and LLM-call means use all 18 rows per approach.

## Interpretation

A2 has the lowest observed mean and median elapsed time and the fewest mean LLM calls. A1 is between A2 and A3 on these measures. A3 has the highest elapsed-time and LLM-call means, with a long upper tail that makes its mean substantially higher than its median. These are descriptive comparisons within the six-repository sample.

The recorded success and validation outcomes are identical across approaches (18/18 for each), so the current binary indicators do not distinguish approach reliability. Since every included row changes only `pom.xml`, the results describe build-file migration cases in this sample and do not establish semantic equivalence or performance on broader source-code migrations.

## Completion status and limitations

The original reduced ten-repository configuration planned 90 run cells. The latest saved output has 56 successful run records: six complete repositories (54 rows) and two partial rows from CleverTap/supertest-maven-plugin. CleverTap A3 repetition 1 remains pending after transient Gemini/network failures; three other configured repositories have no run rows. The two partial CleverTap rows are excluded from the balanced comparison. The 90-run configuration is not complete.

The six repositories completed first and all carry the `too_easy` free-fix label. Completion-order selection and the small number of distinct projects limit generalization. Three repetitions within each project do not create additional independent projects, so this report makes no statistical-significance claim. Token-usage metadata is incomplete, and the recorded validation status alone does not prove semantic equivalence.

## Conclusion

Within the team-approved six-repository scope, A2 was descriptively fastest and used the fewest LLM calls on average; A3 was slowest and used the most calls. All recorded runs passed the runner's success and validation checks, leaving no difference in the available binary success outcomes. These findings apply only to this small, easy-classified, completion-order-selected sample.
