# Person 2 results: walkthrough and handoff

## What was done

1. Screened repository candidates for Java 8 evidence, project size, a JDK 17 baseline build, and external-service indicators. The reduced ten-repository manifest contains six `too_easy` free-fix signals, three `inconclusive` signals, and one `infrastructure_blocked` signal. The free-fix label is recorded as a difficulty signal; it is not used as the experiment's run-success outcome.
2. Selected the reduced cohort in `data/final_experiment_repos_reduced10.csv` and configured A1, A2, and A3 with three repetitions per repository in `experiments/experiment_person2_reduced10_final.json`.
3. Ran the experiment. The runner saved 56 successful run records, but repeated transient Gemini/network failures stopped progress at CleverTap/supertest-maven-plugin, A3, repetition 1. The runner's output folder remains under the local ignored `results/` directory.
4. The team approved working with six repositories. The balanced analysis uses those six complete repository matrices: 6 repositories × 3 approaches × 3 repetitions = 54 records. Two partial CleverTap records are excluded from the comparison.

## How to read the result

- Each approach has 18 completed run rows and 18 recorded validation-success rows.
- A2 has the lowest mean and median elapsed time and the fewest mean LLM calls in this sample.
- A3 has the highest mean and median elapsed time and the highest mean LLM-call count. Its elapsed-time range includes one long run, so its mean is much higher than its median.
- A1 lies between A2 and A3 on elapsed-time and LLM-call means.
- All 54 analyzed rows report `pom.xml` as the changed file. The results therefore describe build-file migration cases in these repositories; they do not demonstrate broader source-code migration quality.
- All six analyzed repositories are classified `too_easy` by the free-fix screening signal. Do not generalize this result to the inconclusive or infrastructure-blocked projects.
- The 18 run rows per approach come from six projects repeated three times. They are not 18 independent projects. These are descriptive findings, not a statistical-significance claim.

## Files for review

- `paper/person2_results_evaluation.md`: report-ready Results and Evaluation text, with conclusion and limitations.
- `data/person2_reduced10_balanced_subset.csv`: 54 rows used for the approach comparison.
- `data/person2_reduced10_partial_results.csv`: all 56 saved run rows, including the two partial CleverTap runs.
- `data/person2_reduced10_approach_summary.csv`: approach-level metrics generated from the balanced CSV.
- `paper/figures/person2_runtime_and_calls.png` and `.pdf`: runtime and LLM-call distributions.
- `scripts/summarize_person2_results.py` and `scripts/plot_person2_results.py`: reproducible summary and figure commands.

The full runner checkpoint and raw JSONL remain local and are ignored by Git. The CSV files are shareable analysis exports; they are not a replacement for the local checkpoint when resuming the run.

## Reproduce the analysis artifacts

From the repository root:

```powershell
python .\scripts\summarize_person2_results.py
python .\scripts\plot_person2_results.py
```

The experiment itself remains resumable only while its local `results/person2-reduced10-final-2026-12-16/` folder is preserved. Its current pending run still depends on Gemini/network availability.
