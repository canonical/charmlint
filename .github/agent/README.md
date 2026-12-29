# The agent workflow

An agent turns approved issues into pull requests, and revises its own pull requests after review. It runs in GitHub Actions with open-weight models through OpenRouter. It opens PRs as `prints-charming-bot`, and a maintainer reviews and merges them like any other PR. The code is in `.github/agent/`, and the workflows are `.github/workflows/agent.yaml` and `.github/workflows/agent-weekly.yaml`.

## Using it

Label an issue `agent` to approve it. The agent plans the change, implements it, measures it over the charm corpus, reviews it, and opens a PR. The PR is always a draft, because CONTRIBUTING.md asks for a person to review a tool-written PR before it leaves draft; the PR body lists any review finding or possible miss that is still open.

Label an issue `agent:plan-only` to see the plan first. The agent posts the plan as a comment and stops. Edit the plan in that comment if it needs changing, then label the issue `agent` to implement it. The same works when the agent decides an issue is out of scope or needs a design decision: it posts the plan with that verdict, and changing the verdict to `PROCEED` before labelling the issue `agent` again overrides it. For a design decision the agent also adds the `needs design` label, and it won't run on an issue that has it, so remove that label too. Only edits by allowlisted users count.

Labelling an issue `agent` again makes a new plan unless the latest plan comment says `PROCEED` and hasn't been implemented. So after the agent's PR is closed, or after a verdict that nobody changed, the agent plans from the issue as it is now.

To revise a PR, submit a review that requests changes. The agent addresses the review comments, measures and reviews the change again, pushes a new commit and comments with what it did, its answers to the review and any points still open. It includes the new corpus report and updates the marked report in the PR description. If the description has no usable markers, the revision comment says the body was left as it was. If the branch moved during a revision with no code changes, the agent still posts its answers and open points, with a notice explaining why it skipped the corpus report and description update. It revises a PR at most three times. The review event itself only starts a run of the workflow on the default branch, so a revision runs with the same credentials and checks as a new PR. GitHub may not start a workflow for a review on a PR that has a merge conflict, which agent PRs often get from `docs/reference/rules.md`, and then nothing says so: resolve the conflict and submit the review again, or run the workflow by hand in `revise` mode with the PR number and review ID.

Only labels and reviews from users in the `AGENT_ALLOWLIST` variable count. If someone else edits the issue after it's labelled, the agent doesn't run, and comments to say so. The same goes for revisions: an edit since the run that opened the PR stops them, with a comment on the PR, and so does a review that someone else edited. The agent reads the issue without its HTML comments, link reference definitions and invisible characters, which whoever approved it couldn't see, and leaves out a maintainer's comment that someone else edited.

At most `AGENT_MAX_OPEN_PRS` agent PRs are open or being made at a time. An issue labelled while that many are open waits. A scheduled run twice a day picks up the oldest waiting issue, including a plan-only one. It also catches labels that GitHub dropped: only one triage runs at a time, and GitHub keeps only the newest one waiting, so labelling several issues at once can leave some for the scheduled run.

The workflow can also be run by hand, with an issue number, from the Actions tab. Re-running a run doesn't help: a failure removes the `agent` label, so a re-run of a labelled run finds nothing to do, and "Re-run failed jobs" doesn't run the agent and publish jobs again, because they only run in the attempt that triage ran in, so that each run is checked. Label the issue again, or run the workflow by hand.

A run that runs out of budget or time once its change has passed the checks and the corpus rounds still opens a PR, from the last version of the change that passed them. The first item in the PR's open list then says which steps didn't happen, such as the review or the re-review of a fix.

When a run fails, the agent comments on the issue with a link to the run, removes `agent` and adds `agent:failed`. Every stage's prompt, transcript and output is kept as an artefact of the run for 90 days. If the publish job itself is cancelled or times out, `agent:running` stays on the issue and nothing will run it again; remove that label by hand.

## How it runs

The workflow has three jobs.

| Job | Credentials | What it does |
|---|---|---|
| triage | read-only token, plus adding `agent:running` and starting a revision run | Checks who applied the label and whether the issue changed since, and snapshots the issue. No model. |
| agent | the OpenRouter key, held by a proxy | Runs the pipeline. No GitHub write access. |
| publish | the bot's token | Checks the patch, commits it as the bot, pushes `agent/issue-N` and opens the PR. No model. |

The pipeline and every tool the models use run as an `agent` user, in a systemd unit of their own. That user has no `sudo`, `cron` or `at`, can't see other users' processes or read the runner's home directory, and gets none of the job's tokens. Once its Python environments are installed, its firewall rules let it reach only the key proxy on localhost, not even DNS. The pipeline's unit also has a cgroup filter that allows only localhost, because harden-runner keeps inserting ACCEPT rules above the agent's chain while the job runs. The job checks all of this before the pipeline starts: both network blocks, that neither user can use `sudo`, that `agent` can't read the runner's home or see other users' processes, and that it can't write to any directory on `PATH`, where it could leave a command for a later step to run. When the pipeline ends, the job stops the unit and fails if any `agent` process is left. The agent user packs its own outputs, and the runner unpacks them, so no root process copies from a directory the agent controls.

The OpenRouter key is held by a proxy that runs as a third user and reads the key from standard input. The proxy only forwards the configured models, each pinned to one provider that keeps no data (OpenRouter's zero data retention), at the model's released precision. Each request reserves a worst-case cost before it is sent, and the proxy refuses requests once the run's spending and reservations reach one and a half times `AGENT_BUDGET_USD`. When a request for a stream is answered with a 408, 429 or 5xx status, or the stream starts with one of those errors or one without a code (a provider out of capacity or limiting requests, for instance), the proxy sends the request to the same provider again, after pauses of 15 seconds to 4 minutes, up to five times, and charges nothing for the failed attempts (OpenRouter's documentation doesn't say whether they're billed, so this assumes they aren't). pi sees only keepalive comments until a stream has content, or the last error, which comes as an error event in the stream. pi may then send the same request again itself, up to three times, and the proxy doesn't go through the pauses again for those.

Because the agent could write any of the agent job's output, the publish job checks all of it. It builds on the commit triage recorded, not one the agent names. It applies the patch and then checks the result: only the rule code, tests and `docs/reference/rules.md` may change, and only as ordinary files. Rule code may only import a short list of modules, and new tests may not import modules such as `subprocess` or `os`, because they run in CI on the bot's PR. These checks catch the obvious cases; a maintainer's review is still what stops harmful code. It writes the commit message itself. In the PR text it escapes raw HTML, and removes links to unexpected sites, anything shaped like a secret and closing keywords, breaks @-mentions so they notify no one, and then adds `Fixes #N` itself. Plans are posted inside a fenced block, so what a maintainer reads on the issue is exactly what a later run uses.

| Item | Answer |
|---|---|
| Trigger | An allowlisted maintainer's `agent` or `agent:plan-only` label, the scheduled drain, a changes-requested review from an allowlisted reviewer, or a manual run |
| Permissions | Agent job: `contents: read` and the OpenRouter key through a proxy. Publish job: the bot's token, scoped to this repository |
| Data boundary | Public only: charmlint, its public issues, and the public charm corpus |
| Models | GLM 5.3 (Sail Research, fp8) and Kimi K2.7 (CoreWeave, int4) through OpenRouter, zero data retention only |
| Spending limit | The OpenRouter key's credit limit, and `AGENT_BUDGET_USD` per run (default $8), enforced by the key proxy |
| Timeout | `timeout-minutes` on each job, and bounded fix rounds in the pipeline |
| Failure behaviour | A comment on the issue with the run link, and the `agent:failed` label. Nothing else is blocked |
| Audit trail | The Actions log, every stage's outputs as artefacts, and a link to the run in each PR |
| Human approval | A label before any work, and a maintainer's review and merge after |

## The corpus

The agent measures every rule over the same charm corpus that [CONTRIBUTING.md](../../CONTRIBUTING.md#measure-a-rule-over-the-corpus) describes, with the same `tools/corpus_run.py`. A weekly workflow clones the charms in hyrum's charm list (pinned to a commit in `agent-weekly.yaml`, and bumped by hand), drops build output and large files, and stores the result in the Actions cache. The agent job uses the newest copy.

## Setting it up

1. Give `prints-charming-bot` write access to the repository.
2. Create a fine-grained token for the bot with access to this repository only, and contents, pull requests and issues read and write. Don't give it the workflows or administration permissions. Set it to expire in 90 days.
3. Create two environments, both restricted to the default branch:
   - `agent-llm`, with an `OPENROUTER_API_KEY` secret. Give the key a credit limit and a 90-day expiry.
   - `agent-publish`, with the bot's token as `AGENT_PAT`.
4. Set these repository variables:
   - `AGENT_ALLOWLIST`: GitHub logins whose labels and reviews count, separated by commas.
   - `AGENT_BOT`: the bot's login (`prints-charming-bot`).
   - `AGENT_BOT_NAME` and `AGENT_BOT_EMAIL`: the commit author for the bot's commits. Use the bot's `noreply` address.
   - `AGENT_MAX_OPEN_PRS` (optional, default 2) and `AGENT_BUDGET_USD` (optional, default 8; a hard issue costs $6-9, so give it more if its runs stop before the review fixes). The models each stage uses are set in `.github/agent/run.py`, and their providers in `.github/agent/key_proxy.py`; the key proxy forwards exactly those.
   - `AGENT_MODELS` (optional), to change a stage's model or a model's provider without a change to the code, for instance when a provider stops serving a model. It's JSON, and either part can be left out:

     ```json
     {
       "stages": {"plan": "moonshotai/kimi-k3"},
       "routing": {"moonshotai/kimi-k3": {"only": ["fireworks"], "quantizations": ["fp8"]}}
     }
     ```

     `stages` gives any of `plan`, `impl`, `classify`, `review`, `pr`, `trim` and `critique` a model, by its OpenRouter slug. `routing` pins a model to exactly one provider, by OpenRouter's provider slug, and optionally to the quantizations it may serve the model at; a model a stage uses needs a pin, here or in the code. The proxy adds zero data retention and no fallbacks to every pin, and refuses to start, so the run fails before any model call, if the value isn't valid. Pick providers from [OpenRouter's zero-data-retention endpoints](https://openrouter.ai/docs/guides/features/zdr): no others are allowed. The run notes the value it used.
   - `AGENT_MIN_CHARMS` (optional, default 600): the fewest charms a weekly corpus snapshot may have before it's saved; a snapshot with fewer means clones failed.
5. Create the labels `agent`, `agent:plan-only`, `agent:running`, `agent:failed` and `needs design`.
6. Check that the branch rules for the default branch require a review that the bot can't give, so its PRs can't be merged without a maintainer, and add a ruleset for `agent/issue-*` that blocks force-pushes, so the bot can't rewrite a maintainer's commits on its own branches. (A revision with code changes already stops if its branch moved while the agent worked, so this is a second line of defence.) Canonical manages this repository's branch rules centrally rather than in its settings, so both are a change there.
7. Run the "Agent upkeep" workflow by hand once, to build the corpus.

The weekly upkeep workflow also opens an issue when either credential expires within 14 days or has stopped working, or when the key has less credit left than a week's spending or $10. It opens the issue as `github-actions[bot]`, not as the bot, whose token may be the one that failed.
