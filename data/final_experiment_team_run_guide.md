# Final experiment team split

The 36-project cohort is split into three non-overlapping project batches. Each batch runs A1, A2, and A3 three times for every assigned project: 12 projects x 3 approaches x 3 repetitions = 108 planned runs per person, 324 total.

| Batch | Manifest | Config | Projects | Free-fix mix |
|---|---|---|---:|---|
| Part 1 | `data/final_experiment_repos_part1.csv` | `experiments/experiment_person2_final_part1.json` | 12 | 9 easy, 3 inconclusive |
| Part 2 | `data/final_experiment_repos_part2.csv` | `experiments/experiment_person2_final_part2.json` | 12 | 8 easy, 3 inconclusive, 1 infrastructure-blocked |
| Part 3 | `data/final_experiment_repos_part3.csv` | `experiments/experiment_person2_final_part3.json` | 12 | 8 easy, 4 inconclusive |

All three configurations use `gemini-3.8-flash`, A1/A2/A3, three repetitions, a 3,000-token knowledge budget, and four maximum migration attempts. Keep these values identical. Do not assign different approaches or repetitions to different people; each person owns complete project blocks so all three approaches stay paired on the same projects.

Each person must:

1. Pull the project branch and install the Python requirements.
2. Use their own Google project/API key. Prefer setting `GOOGLE_API_KEY` in the current PowerShell session with the secure prompt below; never commit, log, or message the key.
3. Check their own AI Studio project’s active model quota and available spend before running. Keys from separate Google projects have separate project-level quotas; exact limits can differ.
4. Ensure the 12 local checkouts listed in their manifest exist at the pinned commits. Candidate checkouts are local data and are not included in Git.
5. Run only their assigned config, for example:

   ```powershell
   python -m experiments.runner --config .\experiments\experiment_person2_final_part1.json
   ```

6. Preserve the entire `results/<experiment_id>/` folder, including raw JSONL, checkpoint, normalized CSV, summary CSV, and experiment metadata. If the runner reports `paused_quota`, wait for that Google project’s quota reset and rerun the exact same config. The runner resumes from the pending run; do not change the experiment ID or edit results. Other provider/build failures remain recorded as outcomes and should not be relabeled.

For one Windows PowerShell session, define this helper once. It prompts without echoing the key and keeps it only in the current process environment:

```powershell
function Set-GeminiKey {
  $secure = Read-Host "Paste the API key for the Google project you are using" -AsSecureString
  $ptr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
  try { $env:GOOGLE_API_KEY = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($ptr) }
  finally {
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($ptr)
    $secure.Dispose()
  }
}
```

After each batch, clear it with `Remove-Item Env:\GOOGLE_API_KEY` before entering another project’s key.

The three raw result sets must be reconciled and combined before reporting the overall 324-run results. The team split changes who runs which projects, not the study model or settings.
