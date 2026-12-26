# Dependency triage

Open **Actions → Dependency triage** to inspect the Tuesday report (07:37 UTC)
or run it manually on the default branch. Pull requests run offline tests only.
The report reads same-repository Dependabot PRs targeting the default branch,
lists failed checks first and links to the checks tab. Version hints come from
the last commit's standard Dependabot sentences. Rebases, grouped updates
and unfamiliar formats may omit some hints. No PR is authorized by this report.

To enable optional suggestions, configure a dedicated, restricted OpenAI project
key as the Actions secret `MAINTENANCE_OPENAI_KEY` and set the repository variable
`MAINTENANCE_AI=true`. Keep it off until usage and billing are approved.
One Responses API call per run sends PR numbers and up to ten parsed update
hints for each of the first three failed PRs. No code, logs, descriptions or
credentials are included in model input. The output is public in the run summary.
No tool execution, automatic retries, merge, issue creation or release.
Set the variable to false to stop requests. A token limit per call is not a spending cap.

Run locally with Python 3.11+ and an authenticated GitHub CLI from the repository root.

```sh
python3 -B -m unittest discover -s .github/maintenance
export GITHUB_REPOSITORY=$(gh repo view --json nameWithOwner -q .nameWithOwner)
python3 -I .github/maintenance/report.py collect | python3 -I .github/maintenance/report.py report
```

For a failure, verify the current SHA, inspect the first failed step and try the
smallest isolated change on a separate branch. Keep major migrations separate.
Use the project's existing CI commands and preserve the zero-runtime-dependency
contract. Check for an existing fix before opening a draft.

## Minor auto-merge

A completed Dependabot CI run and a six-hour schedule recheck open proposals from
trusted master. A manual run previews decisions. Set the repository variable
`DEPENDABOT_MINOR_AUTOMERGE=off` to suspend writes.

Only a single verified bot commit directly on current master can qualify. Every
entry must document a minor version increase. Unknown formats, mixed updates,
outdated bases, review threads and failed or pending checks stay open. The
workflow reads metadata only and rechecks the exact head before one conditional
squash merge. Keep strict branch protection and required checks enabled.
