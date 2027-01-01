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

## npm minor and patch auto-merge

Successful CI and CodeQL runs for same-repository Dependabot npm PRs wake
the policy on trusted master. A separate read-only job verifies the run through
the Actions API. After a short delay for status propagation the merge job
rechecks open PRs from scratch, oldest eligible first. It never uses artifacts,
caches or code from the triggering run. The two-hour schedule remains a fallback
for late checks and missed events.
A manual run previews decisions. Set the repository variable
`DEPENDABOT_MINOR_AUTOMERGE=off` to suspend writes.

Only a single verified bot commit directly on current master can qualify. Every
entry must document a stable minor or patch increase matching the signed text.
Only existing root npm manifests and locks may change. Workflow updates, unknown formats,
outdated bases, review threads and failed or pending checks stay open. The
workflow reads metadata only and rechecks the exact head before one conditional
squash merge. Dependabot checks npm daily with automatic rebasing and a seven-day
cooldown on new updates. To enable assisted refresh set DEPENDABOT_REFRESH=true and store a
repository-scoped, 30-day Issues write credential in DEPENDABOT_REFRESH_TOKEN.
No code permission is needed for this credential. Rotate it before expiry.
Remove the variable to suspend just this job.

Only a first scheduled attempt can post a command. It asks for one rebase
of a stale single signed routine update with green checks and clear reviews.
If the exact same head remains behind after at least two hours it can request
one recreate. This discards changes made after the last inspection if the bot
processes the comment later. Do not edit bot branches. Set the blocked label
before intervening and check pending commands. Owner comments with a head
marker record attempts. Preserve these comments. The job warns after the
fallback or when history is incomplete. Manual runs only preview.
Keep strict branch protection and required checks enabled.

## Hosted maintainer

The Hosted maintainer workflow runs every four hours on GitHub-hosted Linux
runners. Enable MAINTENANCE_AI and HOSTED_MAINTAINER with the value true on
the default branch. Set HOSTED_MAINTAINER to false to stop this workflow
without stopping dependency triage. The repository must allow GitHub Actions
to create pull requests. The publisher uses GITHUB_TOKEN only. GitHub may
require a maintainer to start regular CI on Actions-created PRs.

Manual dispatch previews only. With an empty queue it asks the Responses API
a synthetic README question. It exercises a failing fixture, a corrected
fixture and the full project suite in disposable containers. It never writes
to branches, issues or PRs. Scheduled empty runs make no model call.

Each run considers one task. It checks up to 100 recent open items and prefers
follow-ups on untouched automation drafts, then issues and failed dependency
groups. The model sees public issue text and comments, README, file names and,
for repairs, one source file, project guidance and relevant previous bot
review feedback. Two Responses calls maximum per run, storage disabled.
Use no-ai or human-only to opt out. Sensitive keyword filtering is best effort.
Keep private reports out of public issues.

Replies use exact README evidence or a request for a minimal example.
Repairs must include a JSON regression case and one source edit. The case
must fail first and pass after the change. The runner installs tools before
the trial. Candidate code runs offline without host writes, repository
credentials, or workflow command output. Only a separate job can publish.
It rechecks the current queue and base, creates a draft and references the
source item. Up to two follow-up revisions can address failed build checks or
Codex findings on the current draft. Human branches are never updated.

For verified failing Dependabot groups, the runner can isolate a single
compatible development tool bump on the default branch. It never checks out
the PR. Major changes, workflow edits and incompatible cases remain manual.
Check Actions warnings for deferred items. A 30-day artifact records a digest
of the item revision and the decision, without conversation content.
No approvals, merges, releases or issue closure are performed by this workflow.

## Bugfix releases

The Bugfix release workflow runs hourly on GitHub-hosted runners when
`BUGFIX_RELEASE=true`. It uses the repository's existing `MAINTENANCE_OPENAI_KEY`
for one structured assessment of an eligible public PR. It supports human-authored
bugfixes from the repository and from forks. The diff may contain library
TypeScript, tests and README changes. A manually dispatched run defaults to a
read-only replay of #459. Enable its `apply` input to process the live queue.

External PRs enter this workflow after `ltwlf` submits an **Approve** review
for the current PR head in GitHub. A new head requires a new review. The workflow
checks the owner's review again immediately before merging. Existing CI and
branch protection still apply.

The workflow builds an independent JSON regression from public library calls.
It requires the expected mismatch on the trusted base and success with the
candidate source in an offline container. The apply job rechecks the head,
base, required checks and review threads. It can approve ordinary PR CI for the
verified head. Branch protection applies to both the bugfix and the version PR.

One bugfix release is reconciled at a time. The release PR and the Publish run
are tied to the fix commit. The npm version, Git commit and tag must agree before
the workflow writes the GitHub release and replies or resolves linked issues.
GitHub may close a linked issue as part of the merge. The workflow resumes from
bot-authored merge and release records if a run is interrupted. Set
`BUGFIX_RELEASE=false` to pause it. Failed runs are visible in Actions.

GitHub feature requests enter the weekly draft queue once `ltwlf` applies
`feature-approved` to the issue. The chooser checks the last label event and
the issue's current update time. Reapply the label after the issue changes to
approve the revised request.
