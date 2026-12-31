# tnwks-workflow-agents

The workflow agents of tnwks and the parts that run them, as one image. A
workflow agent does one job, for example the review of a Renovate update.
It runs one time in a sandbox of its trust domain, behind a run receiver that
takes a call with a token, makes a Job from a fixed template, and gives back
the answer. The design is effort 0003 of tnwks-coe (the agent platform).

```text
trigger --POST /runs, token--> run receiver --Job from the template--> run job
                                                                         |
          openshell sandbox create (this image, `serve`, AGENT_NAME) <---+
          port forward with the client certificate, GET /ping, POST /invocations
          answer, then sandbox delete (also on an error and on SIGTERM)
```

| Part | Where | What it does |
| --- | --- | --- |
| The container contract | `src/contract/` | `POST /invocations` and `GET /ping` on port 8080 for the agent that `AGENT_NAME` names. It flushes the spans of a run before its answer, and keeps the text of a run out of each span |
| The workflow agents | `src/agents/<name>/` | One package each: its loop, its prompt, its tools. Today: `merge-check` and `renovate-reviewer` |
| The run job | `src/run_job/job.py` | Starts a sandbox, sends the input, prints the answer, deletes the sandbox |
| The sweep | `src/run_job/sweep.py` | Deletes each run sandbox that is older than its time limit |
| The run receiver | `src/run_receiver/` | The API below. It checks the token and the agent name, and makes one Job for one key |

## The run receiver API

Each call but `/healthz` needs the header `Authorization: Bearer <token>`.
The token is `RUN_RECEIVER_TOKEN`, from a Secret. A call with no token or a
wrong one gets `401`.

### `POST /runs`

```json
{"agent": "renovate-reviewer", "input": {"repo": "owner/name", "pr": 7, "head_sha": "<40 hex>"}, "key": "renovate-review-7-<sha>", "wait": true}
```

| Field | Rule |
| --- | --- |
| `agent` | A name in the list of agents (the config file). Another name gets `404` |
| `input` | A JSON object: the `input` of the contract of that agent. At most `RUN_RECEIVER_MAX_INPUT_BYTES` (256 KiB) as compact JSON, or `413` |
| `key` | The key of the run: 1 to 200 characters, letters, digits, `.`, `_`, `-`, and a letter or digit first. It names the Job (`run-<20 hex of sha256(key)>`) |
| `wait` | Optional, default `true`: answer when the run ends. `false`: answer at once |

Any other field gets `400`. The caller sets nothing of the Job but these.

| Status | Body | When |
| --- | --- | --- |
| `200` | `{"key", "agent", "job", "created", "status": "succeeded", "output": {...}}` | The run ended, and the agent answered. `output` is the `output` of the contract. `"output_kept": false` in place of `output` when the output is no longer kept (below) |
| `202` | `{"key", "agent", "job", "created", "status": "running"}` | `wait` is `false`, or the run did not end in its time limit plus 60 s |
| `400` | `{"error"}` | The body is not valid |
| `401` | `{"error"}` | No token, or a wrong one |
| `404` | `{"error"}` | The agent is not in the list |
| `409` | `{"error", "key"}` | The key belongs to a run with a different agent or input |
| `413` | `{"error"}` | The input is too large |
| `502` | `{"key", "agent", "job", "created", "status": "failed", "error"}` | The run failed: the agent answered with an error, or the sandbox did not start |
| `503` | `{"error"}` | The cluster API did not answer |
| `504` | `{"key", "agent", "job", "created", "status": "timed_out", "error"}` | The Job reached its time limit (`activeDeadlineSeconds`) |

**One run for one key.** A second call with the same key, the same agent and
the same input makes no second Job. It gets `"created": false` and the same
run: `202` while it runs, and the same answer when it ended. With a different
agent or input it gets `409`. The Job, and so the key, stays until
`ttlSecondsAfterFinished` of the template (7 days in the example); after that
the same key makes a new run.

**A retry is a new key.** The same key always gets the same answer, also a
failure, for as long as the Job stays. So a caller that tries again puts an
attempt number at the end of the key, for example
`renovate-review-<pr>-<sha7>-<n>` with `n` from 1:

- It tries again only after a `failed` (`502`) or `timed_out` (`504`)
  answer, with `n + 1`, and at most 3 attempts in all. It never tries again
  after a `2xx` answer.
- After a call with no answer (a lost connection, a `503`), it calls again
  with the same key: that gets the same run, not a second one.
- The receiver does not change for this: each attempt is its own Job, and the
  Job of each attempt stays as a record. The agent itself must be safe to run
  twice for the same work (the Renovate reviewer posts one comment for each
  head).

**The answer stays with the Job, not with its pod.** The answer of a run is
the result line in the log of its pod. A cluster can delete that pod seconds
after it ends: the pod GC (`terminated-pod-gc-threshold`) deletes the oldest
terminated pods of the whole cluster over the threshold, every 20 s. So the
receiver does not wait for the end of a run to read its log:

- For each running run, it follows the log of the pod as it is written
  (`follow=true`, with its `pods/log` right). It starts on the call that
  makes or finds the run, and from its loop (every
  `RUN_RECEIVER_RECORD_SECONDS`) for a run that no call started, as after a
  restart of the receiver. One follower for one run.
- The run job writes the result line last, just before it exits, and the
  pod GC deletes only a pod that has ended. So the line is in hand before the
  pod can go.
- The receiver keeps the result in the annotation `workflow-agents/result` of
  the Job, and a later call reads the annotation.
- A result of more than 64 KiB (as compact JSON) is kept without its
  `output`: each call gets the `status`, and `"output_kept": false` in place
  of `output`.
- When the receiver was down for the whole end of a run, and the pod went
  before it came back, the answer is the state of the Job: `succeeded`
  (`200`), `failed` (`502`) or `timed_out` (`504`), with `"output_kept":
  false` and no `output`. A failed run says so in `error`. The Job state is
  true: the run job ends with exit code 0 only when the agent answered and
  its sandbox was deleted.
- A kept result changes only an annotation of the Job (a merge patch of
  `metadata.annotations`). If the patch fails, the receiver still answers
  from what it read, and logs one line.

### `GET /runs/{key}`

The state of the run of that key, with the same bodies and codes as `POST`
(no `created`). `404` when no Job has that key.

### `GET /healthz`

`200 {"status": "ok"}`, with no token. For the probes.

## The image contract

| Item | Value |
| --- | --- |
| Image | `ghcr.io/it3e/tnwks-workflow-agents:<version>@sha256:<digest>`. A `vX.Y.Z` release pushes `:X.Y.Z` and `:sha-<short>`. `main` pushes nothing, and nothing pushes `:latest` |
| User | UID 10001, GID 10001, `HOME=/tmp`. Code in `/app/src`, read-only |
| Entrypoint | `python3 /app/src/entrypoint.py`, default command `serve` |
| Root file system | Read-only works. The run job and the sweep need `/tmp` writable (an `emptyDir`): the CLI config goes there |
| Tools | The OpenShell CLI (`/usr/local/bin/openshell`, the release of the sandbox gateway) and the `ssh` client, which the CLI runs for the port forward of the run job |
| Port | 8080 for `serve` and `run-receiver` |

| Command (`args`) | Part | Kubernetes rights of its service account |
| --- | --- | --- |
| `serve` (or none) | A workflow agent, for the agent of `AGENT_NAME` | None. In a sandbox it has no service account token |
| `run-receiver` | The run receiver, a Deployment and a Service | A Role in its own namespace: `jobs` (`batch`): `create`, `get`, `list`, `patch` (the annotations of the kept result and of the record check only); `pods`: `list`; `pods/log`: `get`; `sandboxes` (`agents.x-k8s.io`): `list`, to check the Sandbox record of each run after its end |
| `run-job` | The run job, a Job from the template | None (`automountServiceAccountToken: false`). It talks to the sandbox gateway with the client certificate only |
| `sweep [--dry-run]` | The time limit of the sandboxes, a CronJob | Its own service account, with a Role in its own namespace: `sandboxes` (`agents.x-k8s.io`): `list`, `delete`. RBAC can't limit a `delete` to the run records; the code deletes only a run record that is older than the limit, and an admission policy can check the labels of the record on DELETE |
| `providers` | The provider profiles and providers of the sandbox gateway, a CronJob | None (`automountServiceAccountToken: false`). It talks to the sandbox gateway with the client certificate, and to the GitHub API with a JWT of the App |

### Environment of `serve` (the agent, in the sandbox)

| Variable | What it holds |
| --- | --- |
| `AGENT_NAME` | The agent to serve. The run job sets it with `--env` |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | Optional: the trace collector (OTLP over HTTP). With it, each run flushes its spans before it answers |
| `OTEL_SEMCONV_STABILITY_OPT_IN` | Set by the code to `gen_ai_latest_experimental,gen_ai_unredacted_attributes=`, whatever it held: no prompt, answer or tool text in a span |
| `BIND` | Optional: the listen address, default `0.0.0.0` |

The `renovate-reviewer` agent adds:

| Variable | What it holds |
| --- | --- |
| `MODEL_GATEWAY_URL` | The root URL of the model gateway. The agent calls its Anthropic Messages API, `POST /v1/messages` (a trailing `/v1` is removed) |
| `MODEL_GATEWAY_KEY` | The key of the model gateway, sent as `Authorization: Bearer`. In a sandbox the provider sets a placeholder, and the supervisor puts the key in that header outside the sandbox |
| `MODEL_ID` | Optional: the model name at the gateway, default `agents-workflows` |
| `REVIEW_EFFORT` | Optional: the effort of each model call, sent as `output_config.effort`: `low`, `medium`, `high`, `xhigh` or `max`. Default `high`. Any other value fails the run |
| `GITHUB_TOKEN` | The GitHub credential, from a provider, as above |
| `GITHUB_API_URL` | Optional, default `https://api.github.com` |
| `REVIEWER_REPOSITORIES` | The repositories it may review, comma separated. Any other gets `400` |
| `REVIEWER_MAX_TURNS`, `MODEL_MAX_TOKENS` | Optional limits: model calls in one run (40), output tokens in one call (8192) |

The `merge-check` agent adds:

| Variable | What it holds |
| --- | --- |
| `MODEL_GATEWAY_URL`, `MODEL_GATEWAY_KEY`, `MODEL_MAX_TOKENS` | As for the Renovate reviewer |
| `MODEL_ID` | Unset or `agents-workflows`, the LiteLLM name of the workflow agents. Another name is a config error: a move of the model is a change of that name in LiteLLM |
| `MERGE_CHECK_EFFORT` | Optional: the effort of each call, default `high` |
| `MERGE_CHECK_MODEL_TIMEOUT_SECONDS` | Optional: the time of each call, default 300. A timeout sends the head to the owner |
| `GITHUB_TOKEN` | The token of the reviewer App, from the provider `github-merge-check` |
| `GITHUB_API_URL` | Optional, default `https://api.github.com` |
| `MERGE_CHECK_REPOSITORIES` | The repositories it may check, comma separated. Any other gets `400` |
| `MERGE_CHECK_AGENT_APPS` | The logins of the agent Apps (`name[bot]`) whose pull requests it checks, comma separated |
| `MERGE_CHECK_OWNER_ID` | The numeric id of the user account of the owner: only its comment is an owner command |
| `MERGE_CHECK_APP_ID` | The App ID of the reviewer App, to find its own check runs on a head |
| `MERGE_CHECK_REVIEW_REPOSITORIES` | Optional: the repositories, of `MERGE_CHECK_REPOSITORIES`, where the reviewer App also reviews each agent head (design 0011 v1.3): an approval on a model yes, a comment on each result that goes to the owner. Needs pull requests: write. From 0.10.0 it also reads `.github/CODEOWNERS` of the default branch there: when CODEOWNERS and the tier file do not name the same owner-only paths (in both directions, each rule with an owner), or CODEOWNERS is missing, each head goes to the owner with a comment, never an approval, and CODEOWNERS joins the inputs of the gate |
| `MERGE_CHECK_REVIEWER_LOGIN` | The login of the reviewer App (`name[bot]`), to find its own reviews. Needed with `MERGE_CHECK_REVIEW_REPOSITORIES` |
| `privacy_terms` (request body) | The privacy terms, in the form that `bin/privacy-check` reads. Not a variable of the sandbox: the run job sends them in the body of `POST /invocations`, beside `input`, from its own `PRIVACY_TERMS`. A request with no terms, or terms that do not read, fails the run |
| `MERGE_CHECK_SEAL_URL` | Optional: the URL of the seal records of the write guard, for the seal proof (table `[sealed]` of the tier file) |
| `SEAL_RECORDS_KEY` | Optional: the bearer of that read, from the provider `seal-records`. Without the two variables, no sealed change passes |
| `BETTERLEAKS` | Optional: the scanner, default `/usr/local/bin/betterleaks` (in the image) |

### Environment of `run-job`

The Job template of each agent sets these. The run receiver adds `RUN_KEY`
and `RUN_INPUT` only.

| Variable | What it holds |
| --- | --- |
| `AGENT_NAME` | The agent. It must be the name of the template in the list |
| `RUN_KEY`, `RUN_INPUT` | The key of the run, and the input as a JSON object. Set by the receiver |
| `SANDBOX_IMAGE` | The image of the sandbox: this image, at the same digest as the run job |
| `SANDBOX_POLICY` | The path of the sandbox policy file (a ConfigMap). It must list `/app` as read-only ([`examples/sandbox-policy.yaml`](examples/sandbox-policy.yaml)) |
| `SANDBOX_PROVIDERS` | The providers of the agent, comma separated |
| `SANDBOX_CPU`, `SANDBOX_MEMORY` | Optional limits of the sandbox |
| `AGENT_ENV_<NAME>` | Sets `<NAME>` in the sandbox, for example `AGENT_ENV_MODEL_ID`. One line, at most 8 KiB. A name with KEY, TOKEN, SECRET, PASSWORD, CREDENTIAL or PRIVATE is refused: a credential goes through a provider |
| `PRIVACY_TERMS` | Optional, from a Secret (`secretKeyRef`): the privacy terms of the merge check. The run job sends them in the body of `POST /invocations` as `privacy_terms`, never as a sandbox variable or a command argument, logs them nowhere and gives them to no child process. `AGENT_ENV_PRIVACY_TERMS` is refused: a sandbox variable is on the command line of the CLI, in the store of the gateway and in the Sandbox record |
| `OPENSHELL_GATEWAY_URL` | The sandbox gateway of the trust domain, `https://<service>.<namespace>.svc.cluster.local:8080` |
| `OPENSHELL_MTLS_DIR` | The client certificate (`ca.crt`, `tls.crt`, `tls.key`), from the Secret. Default `/etc/openshell/mtls` |
| `OPENSHELL_GATEWAY_NAME` | The name of the gateway in the CLI config. Default `workflows` |
| `READY_TIMEOUT_SECONDS`, `RUN_TIMEOUT_SECONDS` | The wait for `/ping` (180) and for the answer (1800) |

The run job prints one result line, `workflow-run-result: {...}`, as its last
line on standard output; the receiver reads it from the pod log. Exit codes:
0 the run succeeded, 1 the agent answered with an error, 2 the environment is
not complete, 3 the sandbox did not start or answer, 4 no answer in time, 5
the pod was stopped, 6 the sandbox was not deleted. Each sandbox gets the
labels `workflow-run=true` and `workflow-agent=<name>`, and the name
`run-<7 hex of the key>-<start time in base 36>` (OpenShell takes at most 19 characters).

### The check of the Sandbox record

The sandbox gateway can answer a delete with success and leave the Sandbox
record (`agents.x-k8s.io`), and then forget the sandbox (OpenShell 0.1.8 did).
So the run receiver checks the record of each run after its end. When a Job
with a kept result ended at least `RUN_RECEIVER_SANDBOX_GRACE_SECONDS` ago,
the receiver lists the records made by OpenShell (label
`openshell.ai/managed-by=openshell`) and finds the one of the run: by the
sandbox name in the kept result, or by the prefix of the key
(`run-<7 hex>-`) when the result line was lost. It writes the annotation
`workflow-agents/sandbox-record` on the Job, `gone` or `left: <sandbox>`,
and `GET` shows it as `sandbox_record`. A record that is still there logs
one line `ERROR run_receiver: run <job>: the Sandbox record of <sandbox> is
still there ...`. The answer of the run does not change: the run job only
sees what the gateway answered, so the result can still say
`sandbox_deleted: true`. The sweep removes the record after its age limit,
and its CronJob fails then, so the alert on a failed CronJob sees it. A
failed list logs one `WARNING` line for each new error and leaves the Jobs
for the next check.

### Environment of `run-receiver`

| Variable | What it holds |
| --- | --- |
| `RUN_RECEIVER_TOKEN` | The token of the callers, at least 32 characters, from a Secret |
| `RUN_RECEIVER_CONFIG` | The list of agents. Default `/etc/run-receiver/agents.yaml` |
| `POD_NAMESPACE` | Its namespace, from the downward API. Each Job goes there |
| `RUN_RECEIVER_MAX_INPUT_BYTES`, `RUN_RECEIVER_POLL_SECONDS` | Optional: 262144, and 2 |
| `RUN_RECEIVER_RECORD_SECONDS` | Optional: the wait between two rounds of the loop that follows the runs no call started and keeps the results of ended Jobs. Default 10; `0` turns the loop off |
| `RUN_RECEIVER_SANDBOX_GRACE_SECONDS` | Optional: the wait after the end of a run before the loop checks its Sandbox record. Default 60 |

### Environment of `sweep`

`OPENSHELL_GATEWAY_URL`, `OPENSHELL_MTLS_DIR` and `OPENSHELL_GATEWAY_NAME`
as for the run job, `KUBE_API_URL` and `POD_NAMESPACE` (optional: by default
those of the pod and its token), `SWEEP_MAX_AGE_SECONDS`
(default 3600), and `SWEEP_DEADLINE_SECONDS` (default 420). Set the age above
the `activeDeadlineSeconds` of each template plus its
`terminationGracePeriodSeconds`, so that a record older than it belongs to no
live run. Set the deadline under the `activeDeadlineSeconds` of the sweep Job.

The sweep deletes each old run sandbox that the gateway lists, through the
gateway, and then checks its Sandbox record. It also lists the run records
(a run name, made by OpenShell) through the Kubernetes API, and removes each
one that the gateway does not list and that is older than the limit by both
its name and its `creationTimestamp` (`DELETE` with `Foreground` and the uid
of the record it read; a 404 counts as gone, a 409 leaves it for the next
sweep). A record that the gateway left or forgot fails the sweep (exit 1)
after its removal, with one `ERROR sweep:` line. The sweep starts no
removal that its deadline has no time for, and fails with a line that says
how many are left. If the gateway list fails, the sweep fails, and each
record is left to the age rule alone.

The age of a record is the younger of two clocks: the start time in its
name (the clock of the node of the run job) and its `creationTimestamp`
(the clock of the API server), against the clock of the node of the sweep.
A skew between them makes a record look younger or older by the skew only.
Keep the margin between the age limit and the time limit of a run (3600 s
against 2400 s and 90 s of grace in the example) far above any skew.

### Environment of `providers`

`OPENSHELL_GATEWAY_URL`, `OPENSHELL_MTLS_DIR` and `OPENSHELL_GATEWAY_NAME` as
for the run job; `PROVIDER_PROFILES_DIR`, the provider profiles (`*.yaml`,
default `/etc/workflow-providers/profiles`); `MODEL_GATEWAY_KEY`, the key of
the trust domain at the model gateway; and for the GitHub App of the
reviewer, `GITHUB_APP_ID`, `GITHUB_APP_KEY_FILE` (the private key, default
`/github-app/private-key.pem`, read by `openssl` only), `GITHUB_REPOSITORY`,
`GITHUB_APP_PERMISSIONS` (`name:read|write`, comma separated) and
`GITHUB_API_URL` (default `https://api.github.com`).

Each run imports each profile that the gateway does not have and updates
each one whose file changed (the sha256 of the file is the annotation
`workflow-agents/source-sha256` of the profile), updates or creates
`model-gateway`, then gets a new installation token of the App and updates
or creates `github-reviewer` with it. Before the token, it compares the
permissions of the App and of its installation with the list: more than the
list logs `app-drift result=drift detail=<names>` and the token is still
scoped to the list; less than the list fails the run. From 0.11.0, on an
installation of selected repositories, it also reads the repositories of the
installation, with a token of metadata read only that it then drops: each
repository that neither the list of `github-reviewer` nor the list of
`github-merge-check` names is drift, `extra:repository:<owner/name>` (at most
20, then a count), and `extra:repository:unread` when the list does not read.
The reviewer App holds contents write (design 0011 v1.3), so it must sit only
where a list needs it. Each credential is an
env var of the CLI (`--credential NAME`), never a command argument, and no
key or token goes to the log.

When `SEAL_RECORDS_KEY` is set, the run last updates or creates `seal-records` with
it (the profile `workflow-seal-records`: GET `/seals` of the write guard only), for
the seal proof of the merge check. Without it, the run logs
`provider seal-records: not configured`.

Log lines and exit codes, as the alerts of tnwks-ops read them: `workflow-providers
result=ok` and exit 0; one `workflow-providers result=failed step=<step>
name=<name>` line and exit 1, with step `gateway`, `profile-export`,
`profile-import`, `profile-update`, `provider-create`, `provider-update` or
`github-token`; `step=config` and exit 2 when `OPENSHELL_GATEWAY_URL` is
not set. A failure before the token (the gateway, a profile, the model
provider) gets no token. Each `result=` line starts its line.

### The list of agents and the Job template

[`examples/agents.yaml`](examples/agents.yaml) is the form of the config file,
and the tests load it. For each agent: a `batch/v1` Job with no name and no
namespace, `backoffLimit: 0`, an `activeDeadlineSeconds`, `restartPolicy:
Never`, one container named `run-job` with `AGENT_NAME` set to the name of
the agent, and no `RUN_KEY` or `RUN_INPUT`. The receiver refuses to start on a
template that breaks one of these, or that names an agent that the image does
not have. It changes a template in these places only: `metadata.name`,
`metadata.namespace`, the label `workflow-agents/agent` (on the Job and the
pod), the annotations `workflow-agents/run-key` and
`workflow-agents/fingerprint`, and the two variables.

For the merge check, a second App, when `MERGE_CHECK_GITHUB_APP_ID` is set:
`MERGE_CHECK_GITHUB_APP_ID`, `MERGE_CHECK_GITHUB_APP_KEY_FILE` (default
`/github-app-merge-check/private-key.pem`), `MERGE_CHECK_GITHUB_REPOSITORY`
(one or more `owner/name` of one owner, comma separated) and
`MERGE_CHECK_GITHUB_APP_PERMISSIONS`. The run then makes or updates the
provider `github-merge-check` with a token of that App, after the same drift
check (its lines end with `provider=github-merge-check`). When both
providers use the same App (`GITHUB_APP_ID` and `MERGE_CHECK_GITHUB_APP_ID`
the same, written the same way), the drift check of each compares the App
with the union of the two lists, and its line ends with
`shared=<the other provider>`: the other list is no drift, a permission
outside both lists still is, and each token still asks for its own list only.
`GITHUB_APP_HELD_PERMISSIONS` (or `MERGE_CHECK_GITHUB_APP_HELD_PERMISSIONS`), optional,
names the permissions that the App holds on purpose but no token asks for,
such as `contents:write` for the reviews of design 0011 v1.3 (GitHub counts
an approving review only from an account with write access). They are no
drift, and no token gets them. Its list may hold
no more than `checks:write`, `actions:read`, `contents:read`,
`pull_requests:write` and `metadata:read` (Actions read is for proof 3 of the
class lists: the runs and jobs of the CI run of a head. Pull requests write is
for the reviews on the repositories of `MERGE_CHECK_REVIEW_REPOSITORIES`). More, such as
`actions:write`, fails the step `github-token` with the name
`github-merge-check`. With no App ID the run logs `provider
github-merge-check: not configured` and goes on.

### The providers of the Renovate reviewer

Each provider comes from a provider profile in
[`examples/providers/`](examples/providers/): the gateway imports the profile
(`openshell profile import -f`), and `openshell provider create --type <id>`
makes the provider with the credential. The profile names the address, the
paths and the binaries where the proxy of the sandbox puts the credential in.
The sandbox holds only a placeholder.

| Provider (profile) | Variable in the sandbox | Address and paths |
| --- | --- | --- |
| `model-gateway` (`workflow-model-gateway`) | `MODEL_GATEWAY_KEY`, as `Authorization: Bearer` | `POST /v1/messages` at `litellm-app.ai.svc.cluster.local:4000` |
| `github-reviewer` (`workflow-github-reviewer`) | `GITHUB_TOKEN`, as `Authorization: Bearer` | `api.github.com`: `GET` on `/repos/{repo}/pulls/*`, `/pulls/*/files`, `/contents/**`, `/issues/*/comments`, `/commits/*/check-runs`, and `POST /repos/{repo}/issues/*/comments`, for one repository |

The GitHub credential needs read access to pull requests, contents and
checks, and write access to issue comments, on the reviewed repository only.
It needs no right to merge, push, approve or change a label.

The merge check has its own provider, `github-merge-check` (profile
`workflow-merge-check`), with the reads of `src/agents/merge_check/github.py`
and one write, `POST /repos/{repo}/check-runs`. The tarball of a commit
(only for the proof of the class lists) redirects to `codeload.github.com`,
which the sandbox policy must allow with no credential.

## The merge check

Input `{"repos": ["owner/name"]}`, each in `MERGE_CHECK_REPOSITORIES`. The
answer is `{"status": "done", "lines": [...], "heads": [...]}`, one line for
each open pull request of an agent App that the run handled:
`<repo>#<n> <sha7>: <result>: <reason>`, where the result is `unchanged`,
`success`, `failure` or `action_required`. Design 0011 of tnwks-coe has the
reasons for each rule.

For each such pull request the code reads the comments and the check runs
of the head. When the last `Merge gate` run of the reviewer App on the head
was made from the same inputs (a fingerprint in its `external_id`), the run
goes on. The inputs are those of the pull request (head, base, draft state,
title, body, comments, check runs of other Apps), the blobs on the default
branch of the tier file, the betterleaks config, each exception script and
the workflow file of `build_success_workflow`,
a hash of the code of the agent, and a hash of the privacy terms (never the
terms). So a change of one of them decides each open head again. Else it applies these rules
from the top; the first that matches decides:

| # | When | `Merge gate` |
| --- | --- | --- |
| 1 | The base is not the default branch, or the title, the body or a commit message holds a skip instruction of GitHub Actions | `failure` |
| 2 | A valid owner command names this head | `success` |
| - | The pull request is a draft | `action_required`, no model call |
| 3 | The files, the diff or the tier file can not be read, the tier file is not valid, the pull request has more than 100 files, a path holds a control character, or the code fails on the head | `action_required` |
| 4 | A path, a marked block or a content rule of the hard tier, that no proven exception covers | `action_required` |
| 5 | A file has no diff, or the diff has more than 200,000 characters | `action_required` |
| 6 | The diff holds a privacy term or a secret (betterleaks, with the config of the default branch), or the scan can not run | `action_required`, no model call |
| 7 | The call fails or times out, or the answer is not one JSON line with the id of the pull request, five JSON booleans and a `merge` that matches them | `action_required` |
| 8 | One of the five flags is true: the model reviews the head a second time, with the flags and the reason of the first review. It finds that data is deleted, or that the owner must decide | `action_required` |
| 8 | One of the five flags is true, and the second review finds neither | `success` |
| 9 | All five flags are false | `success` |

The owner command is a comment that holds only `/approve-merge` and the full
head SHA, by the user account `MERGE_CHECK_OWNER_ID` (type `User`, not
through an App), newer than the push of the head (the activity of the
branch) and than the last change of the base. A push makes a new head, so it
voids the command. A push of the head in the activity of the branch whose
`timestamp` is missing or can not be read, or a change of base
(`base_ref_changed` or `automatic_base_change_succeeded`) whose `created_at` is
missing or can not be read, voids it too: the head goes to the owner (rule 3, an error in the merge
check, with a retry), and the run ends as failed so the alert fires.

The tier file is `.github/merge-tiers.toml` of the default branch (never of
the head): `[hard] paths` and `optional_paths`, `[[hard.blocks]]` (a file and two marker lines),
`[hard.content] rules` (`sops`, `link_or_submodule`, `path_out_of_folder`,
`unparsed_yaml`) and `[[exceptions]]` with the proof `number_keys`, `setting_keys`, `classlist` or
`state_move`. `setting_keys` passes a change of the agent config that is only in the single
settings of `SETTING_KEYS` (each is no permission) or in the number limits; the model then reviews it. The `classlist` exception needs a third key, `script`: the path
of the generator on the default branch, which the proof runs. A pattern, a
block, an exception or a `script` that matches no file of the default branch
is an error. A pattern of `optional_paths` may match no file: it is for a
path of the hard tier that does not exist yet (a prompt file, a `skills/`
folder), which is hard from the day it is added. A typo there is not caught,
so a path that exists goes in `paths`. An exception of the class lists:

```toml
[[exceptions]]
path = "kubernetes/apps/flux-system/admission/app/policy.yaml"
proof = "classlist"
script = "kubernetes/apps/flux-system/admission/classlist.py"
```

The optional table `[sealed]` turns on the seal proof (`src/agents/merge_check/seals.py`
holds its rules). Without the table, each encrypted file goes to the owner:

```toml
[sealed]
targets = "kubernetes/apps/ai/agents/infra/agent/config/seal-targets.yaml"
```

`targets` is the target list, a file that `[hard] paths` covers with no
exception. The proof takes the content rule `sops` away from a pull request that
changes all copies of one target of that list on the default branch and no
other path, a changelog fragment included. Each file must be a plain file, and
the sha256 of its bytes at the head must be in one seal record of the write
guard, under one request ID, with no newer seal of the target. A target of
another domain than `infra`, a target with `card: true` and a new file also need a
card ID in that record. Each other rule of the hard tier and the scan of rule 6
still hold. No model reads a sealed file, and no reason holds a digest or a part
of a file. When the write guard gives no whole answer, the head does not pass
and the next run asks again. A pass has the external id `fp:<fingerprint>:seal`:
each run decides it again, since a newer seal is no change on GitHub.

The proof `state_move` reads the file as TOML at the base and the head and
passes one change of the state move of a Terraform root, nothing else
(comments may change). In a step file (top keys `roots` and `step`): one new
`[[step]]` with only `id`, `kind = "move"` and `root`, for a root with no
`version_id`, which may take the place of a move step that has no `done`; or
the handoff record of one root, which adds its `version_id` (`sv-...`) and
`sha256` and adds `done` (the link of an Actions run) to its move step. In a
domain file (top key `groups`): the `backend` of one
`groups.terraform.<name>` goes from `local` to `move`, from `move` to `local`
or from `move` to `state-admin`. Any other change fails the proof, and the
file stays in the hard tier. The model still reads the change.

The top-level key `build_success_workflow` names the workflow file of the CI
run whose job `Build Success` proof 3 counts: a file directly under
`.github/workflows/` on the default branch. As a top-level key it comes
before the first table:

```toml
build_success_workflow = ".github/workflows/build.yaml"

[hard]
paths = [".github/"]
```

With no such key, or a value that is not a file of `.github/workflows/` on
the default branch, proof 3 fails, so each change of the class lists goes to
the owner.

The
proof `classlist` runs the generator of the default branch over the tree of
the head and of the merge base, as data, in a child process with no
variable of the run but `PATH`, `LANG` and `HOME`. It counts only the newest
`Build Success` run of the GitHub Actions App on the head; a run of that
name by another App fails the proof. The check suite of that run must be of
GitHub Actions, for the head SHA and the head branch of the pull request. The
run must also be a job, by id, of a run of the workflow file
`build_success_workflow`: the code lists the runs of that file for the head
SHA (`GET actions/workflows/<file>/runs?head_sha=<sha>`), then the jobs of each
(`GET actions/runs/<id>/jobs?filter=latest`). That workflow run must run the
file (its `path`, without a `@<ref>` suffix), be for the head SHA and the head
branch, run in this repository (not a fork), have the event `pull_request`,
and have ended in success. A `push` run does not count: only a run made for
the pull request does (an owner decision). When the workflow run lists pull requests,
each must be this pull request with its current base branch. A `pull_request`
run runs the workflow file of the merge into the base of its own pull
request, so two more rules hold. No other pull request of the repository,
open or closed, may have the head branch (`GET pulls?state=all&head=<owner>:<branch>`;
one page is enough, as a second entry fails the proof). And the
run counts only when it was made (`created_at`) after the pull request was
opened and after its last change of base (`base_ref_changed` or
`automatic_base_change_succeeded` in `GET issues/<number>/events`). A change
of base whose `created_at` is missing or can not be read fails the proof. A change
of base starts no run, so after one the head stays with the owner until a new
push (or closing and reopening) starts a run. A run with no check suite, in a suite of
another App, commit or branch, or that is not a job of such a workflow run,
fails the proof: another workflow can post a run named `Build Success` with
the token of GitHub Actions, in the same check suite. An error of the Actions
API, or of the reads of the pull requests of the head branch or of the events,
sends the head to the owner (rule 3), and the next run tries again. A
head that adds a
Flux Kustomization stays with the owner.

A model call is one request with no tools: the prompt of
`src/agents/merge_check/prompt.py`, then the block of the pull request (its
id, the changed paths, the diff), never the title, the body, a comment or a
commit message. The code reads the five flags and checks `merge` against
them; it never reads `merge` as the result.

When a flag is true, the model gets a second request: the prompt `SECOND` of the
same file with the flags and the reason of the first review, then the same
block. The code reads `deletes_data` and `needs_owner` of that answer: one of
them true sends the head to the owner, both false let it pass. A second call
that fails, or an answer that is not valid, sends the head to the owner (rule 7).
The prompt has two decided cases that are alone no reason to ask the owner. One
is a move of the release of the agent image. The other is a temporary job on a
scratch copy of a database or a volume, and its removal, when the config in the
diff shows that the job can reach only DNS and the copy, has no access to the
Kubernetes API or the host, and writes to nothing live. A diff that also makes
an app rewrite or delete its live data, with no way back by a revert, goes to
the owner.

Each handled head gets a `Merge gate` run (`success`, `failure` or
`action_required`, the reason in its title and summary, and what made a
success: the owner command or the `Merge check` run). A head with no
`Merge check` run gets one: `success` for five false flags or a head that the
second review clears, `neutral` for a flag that it holds, an error or no call,
with the flags and the reason of each review. Its
`external_id` keeps the flags and the key of the prompt
(`flags:00000:<key>`, the first 16 hex characters of the SHA-256 of the
prompts of the repository). After a flag comes the result of the second review:
`-n` cleared, `-o` the owner decides, `-d` data is deleted (`flags:00001-n:<key>`). A later run reuses an answer that was made under
the same prompt and is newer than the last change of the base, and asks the
model no second time for one head; a new prompt asks it again. A change of
base whose `created_at` is missing or can not be read voids a stored answer, as
it voids the owner command. The scan of rule 6 runs again before a stored
answer counts, so a new privacy term or betterleaks rule holds a head that
already has an answer. When the post of a `Merge check` run fails after the
model answered, the `Merge gate` run keeps the answer in its `external_id`
(`fp:retry:flags:00000:<key>:<time>`, the time of the answer in UTC, such
as `20261216T050000Z`). The check runs API lists only the newest run of each
name, so each later `Merge gate` run of that head carries the same suffix
(`fp:<fingerprint>:flags:00000:<key>:<time>` or `fp:retry:flags:...`) until a
`Merge check` run is posted. The next run that gets past rules 1 to 6 posts
the `Merge check` run from it, with no new model call. That run says in its
title, summary and text that it comes from a kept answer of the same head
and prompt; the reason of the model is not kept.

An error of the code on one head sends that head to the owner (rule 3, the
type of the error and its line in the summary) and the run goes on with the
next head and repository. The run then ends as failed, with the count of
such heads, so the alert of the schedule fires. An error of GitHub on the
list of pull requests or on a post fails the repository, but for the post of
a `Merge check` run that holds a model answer: that head keeps the answer
and counts as a head with an error.

Each `Merge gate` run records the inputs of the default branch that it was
decided on, as one JSON line in its `output.text` (sorted keys):

```json
{"branch":"main","code_version":"<16 hex>","decided_at":"2026-12-16T05:01:00Z","files":{".betterleaks.toml":"<blob>",".github/merge-tiers.toml":"<blob>",".github/workflows/build.yaml":"<blob>","<script>":"<blob>"},"format":"merge-check/main-inputs/v1","main_sha":"<40 hex>","prompt_sha256":"<64 hex>","read_at":"2026-12-16T05:00:00Z"}
```

| Key | Value |
| --- | --- |
| `format` | `merge-check/main-inputs/v1`; a change that is not additive gets a new value |
| `branch` | The default branch |
| `main_sha` | The commit of the default branch for the run: the run resolves the branch once and reads each input of the default branch at that commit |
| `read_at` | When the run resolved `main_sha`, UTC |
| `files` | The blob SHA at `main_sha` of the tier file, the betterleaks config, each exception `script` of the tier file and the `build_success_workflow` file (when the tier file names a file of `.github/workflows/`); `null` for a file that is not there |
| `code_version` | A hash of the code of the agent |
| `prompt_sha256` | The SHA-256 of the prompt of the repository |
| `decided_at` | When the run posted the gate, UTC. It can be minutes after `read_at` when the run asks the model for several heads |

`main_sha` and `read_at`, and the `build_success_workflow` file in `files`,
were added to v1 after its first version. The change
is additive, so the format stays v1: a reader takes the keys it knows and
ignores the others.

The write guard must refuse a green `Merge gate` run:

- with no `output.text`, or one that does not parse as one JSON object;
- whose `format` is not `merge-check/main-inputs/v1` (a gate made before the
  record has none);
- whose `files` differ from the blobs on the default branch now.

A newer commit of the default branch with the same blobs does not void a
gate.

## The Renovate reviewer

Input `{"repo", "pr", "head_sha"}`. The code checks the gates: the repository
is in `REVIEWER_REPOSITORIES`, the pull request is open, its head is still
`head_sha`, and no review comment for that head is there yet. Then the model
reads the pull request with six read tools (the overview with the release
notes, the changed files, a diff, a file at the head, the comments of trusted
authors, the checks) and writes a review. The code posts it as one comment,
with a verdict. The answer is `{"status": "reviewed" | "skipped", "repo",
"pr", "head_sha", "verdict", "comment_url", "reason"}`. The review is
advice; the owner decides. The verdicts (`src/agents/renovate_reviewer/prompt.py`):

| Verdict | Meaning |
| --- | --- |
| `ready` | The update needs no change in the repository, each step has a revert, and the review asks a person to run no check before the merge |
| `needs-changes` | The update needs a change in the repository before it works |
| `one-way` | A step has no revert; the owner must approve it |
| `blocked` | Something outside the pull request must come first. Also when the review asks a person to run a check before the merge that no CI ran: the Checks section names it, with the file of the repository or the release note that asks for it. An image built by its upstream release needs no build here, and a check skipped by its paths filter is not a missing check |
| `unclear` | The review has no verdict line that the code can read |

When more than one verdict applies, the review gives the first in this order:
`blocked`, `needs-changes`, `one-way`, `ready`.

The model is the Strands Anthropic model, on the Anthropic Messages API of
the model gateway. Each call sends the effort (`output_config.effort`), and
the history only grows: no turn is trimmed or summarized
(`NullConversationManager`), so each call starts with the messages of the
call before it. A model bridge behind the gateway matches a call to its live
conversation that way.

## Tests

`task test` builds the image and runs `bin/image-test`, as CI does: a smoke
test, then each test in `tests/` inside the image. The model, GitHub, the
trace collector, the Kubernetes API and the OpenShell CLI are fakes in
`tests/support/`, on 127.0.0.1 in the same container.

| Test | What it covers |
| --- | --- |
| `test_contract.py` | The two paths for each agent of the image. The image with no command serves `AGENT_NAME` on 8080. Each span of a run is at the collector before the answer, and no text of the run is in a span |
| `test_renovate_reviewer.py` | Read tools only, one comment, the gates, the allowed GitHub paths, no untrusted comment in the model input |
| `test_run_receiver.py` | The token, the list of agents, the Job from the template, one run for one key, the status codes, the kept result when the pod is gone, and the check of the Sandbox record after a run |
| `test_seal_proof.py` | The seal proof of the merge check: each rule and each refusal, the strict read of the records and of the target list, off by default, no model call and no content of a sealed file in a log or a post, a fault of the write guard, a push during a run; and the loader of the class lists with unknown tags |
| `test_providers.py` | The providers command with a fake CLI and a fake GitHub App: import, unchanged and updated profiles, created and updated providers, each failed step and its line, the drift line, a token with other permissions, and no credential in a log or a command line |
| `test_run_job.py` | The whole run with a fake CLI and a fake API for the Sandbox records, the delete on each failure and on SIGTERM, and the sweep through the gateway and through the API, with a record that the gateway leaves or forgets |
| `kind/test_on_kind.py` | CI only, on the host of the job: the whole run on a kind cluster (below) |

### The test cluster

In CI, `bin/image-test` then makes a kind cluster with one node
([`tests/kind/up.sh`](tests/kind/up.sh)) and runs
[`tests/kind/test_on_kind.py`](tests/kind/test_on_kind.py) on it. The
cluster has Agent Sandbox and the OpenShell chart of the release of the
`openshell-release` stage of the Dockerfile, in the namespace
`agents-workflows` (the sandbox gateway of the trust domain); the providers
of `examples/providers/`, made by the `providers` command of the image (run
twice: import and create, then unchanged and update) with the real CLI and
gateway and a fake GitHub App; the run receiver with its Role and the list of
`examples/agents.yaml`; and fakes in the image under test: the model gateway
at `litellm-app.ai`, the trace collector at `alloy.monitoring`, and GitHub in
`test-support`. The tests:

1. A run through `POST /runs` answers `200` with the review, the model and
   GitHub got the test credentials from the providers (the sandbox has only a
   placeholder), the spans got to the collector, and no sandbox is left. The
   same key gets the same run, also after the pod of the run is deleted.
   The cluster has the pod GC of the platform (`terminated-pod-gc-threshold:
   1`), and the test deletes the run pod the moment it ends: the answer still
   has the output.
2. A second key for the same head is skipped: one comment for one head.
3. A run job that gets SIGTERM in the middle of a run deletes its sandbox,
   and the sweep (`--dry-run`) finds the sandbox by its label first. The
   receiver and the sweep read the Sandbox records of the real Agent Sandbox
   with their own Roles.

Each kubectl and helm call names the kubeconfig file of the test cluster.
When a step fails, [`tests/kind/dump.sh`](tests/kind/dump.sh) prints the
pods, the events and the logs to the job log. The pins of the cluster are in
[`.github/test-cluster/Dockerfile`](.github/test-cluster/Dockerfile)
(Renovate) and in `up.sh` (kind, helm, kubectl, by hand), the same as in the
agent image repository. Never run it on a workstation that runs a live
cluster: `up.sh` refuses unless `CI=true` or `IMAGE_TEST_KIND=1`.

## Workflow

This repo follows the app-repo standard in
[iT3E/app-repo-template](https://github.com/iT3E/app-repo-template), with
CI from [iT3E/github-workflows](https://github.com/iT3E/github-workflows);
`AGENTS.md` has the short version.

- Changes go through PRs, never straight to `main`. Merge only when every
  check is green (`gh-merge-safe.sh <pr> iT3E/tnwks-workflow-agents`).
- `task precommit:init` installs the hooks: betterleaks, the privacy
  denylist (staged files, git identity, commit message) and ruff format.
- Each PR adds a Changie fragment (`changie new`) or carries the
  `skip-changelog` label. Merging fragments cuts a release (`vX.Y.Z` tag,
  GitHub Release, image `:X.Y.Z`).
- Renovate keeps dependencies current. Patch, digest and non-0.x minor
  updates merge themselves once CI is green; majors wait for review on the
  Renovate Dashboard issue. Template releases arrive as their own
  `renovate/template` PRs. OpenShell (the `openshell-release` stage and the
  CLI) is one group that never merges by itself: the checksums of the CLI
  change by hand, with the chart release in tnwks-ops. The betterleaks
  release of the `Dockerfile` is one group that never merges by itself
  either, as the write guard of tnwks-ops runs the same release.
  Renovate moves the two checksums of the `Dockerfile` with the release: the
  `github-release-attachments` datasource reads them from `checksums.txt` of
  the new release.
