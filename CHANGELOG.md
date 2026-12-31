# Changelog

Notable changes to this repository, newest first. Each PR adds a Changie
fragment under `.changes/unreleased/`; merging to `main` releases them.

## v0.17.0 - 2026-12-31

### Added

* Each run writes one short line with the model calls and the tokens that it used, so the dashboard can show the use of each agent and each run

## v0.16.0 - 2026-12-31

### Changed

* Merge check: a temporary job on a scratch copy that can not reach live data no longer goes to the owner; a change that makes an app rewrite its live data does

## v0.15.0 - 2026-12-30

### Changed

* Dependency updates: pydantic, httpx2, opentelemetry, and a pinned Dockerfile syntax image

## v0.14.1 - 2026-12-30

### Fixed

* Dependency updates: chore(deps): pin image docker/dockerfile to 572cebb (#18)

## v0.14.0 - 2026-12-30

### Changed

* The merge check asks the model a second time when the first review sets a flag. The owner sees the head only when the second review says that he must decide or that data is deleted. The limit of the diff is 200,000 characters, and the new proof setting_keys sends settings of the agent config that are no permission to the model

## v0.13.1 - 2026-12-28

### Fixed

* Dependency updates: chore(container): update image python to 8ecf205 (#84); feat(python): update boto (#86)

## v0.13.0 - 2026-12-28

### Added

* The merge check has a proof for a sealed change: it compares the bytes at the head with the seal records of the write guard. It is off until the tier file has the table [sealed]. The providers command makes the provider seal-records when SEAL_RECORDS_KEY is set

### Fixed

* The classlist proof of the merge check reads YAML files with tags of an app, such as !env_var and !include

## v0.12.3 - 2026-12-21

### Fixed

* Dependency updates: fix(python): update urllib3 to 2.8.1 (#82)

## v0.12.2 - 2026-12-21

### Fixed

* Dependency updates: fix(python): update pyyaml to 6.0.5 (#81)

## v0.12.1 - 2026-12-21

### Fixed

* Dependency updates: fix(python): update python-multipart to 0.0.37 (#76)

## v0.12.0 - 2026-12-21

### Changed

* README: the CODEOWNERS check of the merge check and the drift check of the repositories of the installation of the reviewer App, from 0.10.0 and 0.11.0.

## v0.11.1 - 2026-12-21

### Fixed

* Dependency updates: chore(container): update image python to 608ead8 (#74)

## v0.11.0 - 2026-12-21

### Added

* providers: the drift check of the reviewer App reads the repositories of its installation, with a token of metadata read only, and logs each repository that no provider list names as drift (extra:repository:<name>). The App holds contents write (design 0011 v1.3), so WorkflowAppDrift now fires when it is installed where nothing needs it.

## v0.10.0 - 2026-12-21

### Added

* merge check: on a repository with the review ruleset, CODEOWNERS and the tier file of main must name the same owner-only paths. A mismatch or a missing file sends each head to the owner with a comment of the App, never an approval (design 0011 v1.3, 4.5 item 1).

## v0.9.0 - 2026-12-21

### Added

* A tier file for the merge check and a CODEOWNERS file with the same owner-only paths, so that the reviewer App can review the agent pull requests here and a review ruleset can require the review of the owner on those paths (design 0011 of tnwks-coe).

## v0.8.0 - 2026-12-20

### Added

* The providers job takes GITHUB_APP_HELD_PERMISSIONS, the permissions that a GitHub App holds on purpose but no token of it asks for. They are no drift, and no token gets them. Design 0011 v1.3 needs it for the reviewer App, which holds contents write so that GitHub counts its approval.

## v0.7.1 - 2026-12-20

### Fixed

* The token of the provider github-merge-check may now have pull requests write, for the reviews of the merge check on the repositories of MERGE_CHECK_REVIEW_REPOSITORIES (design 0011 v1.3). Before, the providers job refused that list, so the reviews of v0.7.0 could not be posted.

## v0.7.0 - 2026-12-20

### Added

* Merge check: on the repositories of MERGE_CHECK_REVIEW_REPOSITORIES the reviewer App reviews each agent head (design 0011 v1.3): an approval with the reasons on a model yes, a comment that says why on each result that goes to the owner, and a dismissal of its approval when a head stops passing.

## v0.6.2 - 2026-12-20

### Security

* The privacy check reads PRIVACY_TERMS from the environment privacy, which deploys from main and v* tags only, and a PR is checked by privacy-pr.yaml with the checker of main (app-repo-template v0.20.3).

## v0.6.1 - 2026-12-19

### Fixed

* Release: the caller passes RELEASE_APP_PRIVATE_KEY by name again, so the release job in the environment release gets its key.

### Security

* The release job takes RELEASE_APP_PRIVATE_KEY from the environment release, which deploys from main only, instead of a repository secret (github-workflows v1.17.0).

## v0.6.0 - 2026-12-19

### Added

* The merge check: the proof state_move takes a state-move step file or domain file out of the hard tier when its only change is one move step of a root that has not moved, the handoff record of one root, or one Terraform backend between local, move and state-admin.

## v0.5.1 - 2026-12-17

### Fixed

* merge-check: a push of the head whose timestamp in the activity of the branch is missing or can not be read voids the owner command, and the head goes to the owner (rule 3 with a retry), as for a change of base with no readable time

## v0.5.0 - 2026-12-17

### Added

* merge-check: the tier file takes hard.optional_paths, patterns of the hard tier that may match no file yet (a prompt file or a skills folder), while a pattern of hard.paths that matches no file stays an error

### Fixed

* providers: when the reviewer App and the App of the merge check have the same App ID, the drift check compares the App with the union of the two permission lists, so the other list is no longer drift. Each token still asks for its own list only

### Security

* The run job sends its PRIVACY_TERMS (from a Secret) in the body of the request to the sandbox as privacy_terms, and the merge check reads the terms only from there, so they are on no command line of the OpenShell CLI, in no store of the gateway and in no Sandbox record. AGENT_ENV_PRIVACY_TERMS is refused

## v0.4.0 - 2026-12-17

### Added

* The workflow agent merge-check: for each open pull request of an agent App it sorts the head by the tier file of the default branch, proves the two exceptions in code, scans the diff for privacy terms and secrets, asks the model once with no tools, reads the owner command /approve-merge, and posts the check runs Merge check and Merge gate (design 0011, phase 1)
* The providers command makes the provider github-merge-check from a second GitHub App (MERGE_CHECK_GITHUB_APP_*), when it is configured, with no more than checks write and actions, contents, pull requests and metadata read
* The betterleaks binary in the image, at v1.10.1 (the release of the write guard of tnwks-ops), pinned by its checksums, for the scan of the merge check

## v0.3.11 - 2026-12-14

### Fixed

* Dependency updates: fix(python): update python-multipart to 0.0.34 (#57)

## v0.3.10 - 2026-12-14

### Fixed

* Dependency updates: fix(python): update boto to 1.44.23 (#55)

## v0.3.9 - 2026-12-07

### Fixed

* Dependency updates: fix(python): update boto to 1.44.19 (#44)

## v0.3.8 - 2026-11-30

### Fixed

* Dependency updates: fix(python): update boto to 1.44.14 (#37)

## v0.3.7 - 2026-11-30

### Fixed

* Dependency updates: chore(container): update image python to 168d3a5 (#36)

## v0.3.6 - 2026-11-23

### Fixed

* Dependency updates: fix(python): update charset-normalizer to 3.5.3 (#33)

## v0.3.5 - 2026-11-23

### Fixed

* Dependency updates: fix(python): update boto to 1.44.9 (#32)

## v0.3.4 - 2026-11-23

### Fixed

* Dependency updates: fix(python): update annotated-doc to 0.0.7 (#31)

## v0.3.3 - 2026-11-16

### Fixed

* The Renovate reviewer does not say `ready` when its own text asks a person to run a check before the merge that no CI ran: the verdict is then `blocked`, and the Checks section names the check with the file of the repository or the release note that asks for it. A check is needed only when the docs of the repository or the release notes ask for it; an image built by its upstream release needs no build, and a check skipped by its paths filter is not missing. When two verdicts apply, the order is `blocked`, `needs-changes`, `one-way`, `ready`. The README lists what each verdict means.

## v0.3.2 - 2026-11-16

### Fixed

* The `providers` command ends each unexpected error with the line `workflow-providers result=failed step=<step> name=<name>` of the step that was running, and exit 1, in place of a traceback. An answer of 200 from the code host that is not a JSON object fails the step `github-token`, and a profile file that is not UTF-8 fails the step `profile-import`. The log names only the type of the error, never its text or the text of an answer.

## v0.3.1 - 2026-11-16

### Fixed

* Dependency updates: fix(python): update boto to 1.44.3 (#21)

## v0.3.0 - 2026-11-16

### Added

* The `providers` command: it imports the provider profiles into the sandbox gateway, updates the model gateway provider, gets an installation token of the GitHub App of the reviewer (with the drift check), and updates the GitHub provider. It does what the providers script of the CronJob workflow-providers did, with the same log lines and exit codes, so that the tests and the kind cluster of CI cover it.

## v0.2.0 - 2026-11-15

### Changed

* The run receiver checks the Sandbox record of each run after its end, writes `gone` or `left` in the Job annotation `workflow-agents/sandbox-record` (shown as `sandbox_record`), and logs an ERROR line for a record that stays. The sweep also lists the run records through the Kubernetes API, and removes each old one that the gateway left or does not list. The run job keeps no token. The receiver now needs `list` on `sandboxes` (`agents.x-k8s.io`), and the sweep its own service account with `list` and `delete`: grant them before this release runs.

## v0.1.5 - 2026-11-14

### Security

* bin/privacy-check reads the denylist in two forms: the plain list, and one opaque line that `bin/privacy-check --encode` makes from it. A value that reads as neither stops the check with exit 2. Hits print as "hit: <where>" with every term in it replaced by "[term]", case is ignored outside ASCII too whatever the locale, paths print as they are rather than as escapes, no term number and no count, and a failed search stops the check instead of passing it. The same files as the next app-repo-template release.

## v0.1.4 - 2026-11-14

### Fixed

* run receiver: the output of a run no longer depends on its pod after the end. The pod GC can delete the run pod seconds after it ends (it deletes the oldest terminated pods of the whole cluster), so the receiver now follows the log of each running run (follow=true, no new rights) and keeps the result line when the run job writes it. A result over 64 KiB is answered without its output on every call

## v0.1.3 - 2026-11-13

### Fixed

* renovate reviewer: the comment says the verdict once (a first line of the model text that holds only the verdict is dropped). run receiver: no httpx line for each idle round of the loop that keeps the results (httpx logs at WARNING in the receiver), and one INFO line when the loop keeps a result. The README gives the retry rule of a caller: an attempt number in the key

## v0.1.2 - 2026-11-13

### Fixed

* run receiver: the answer of an ended run stays when the cluster deletes its pod. The receiver keeps the result in the annotation workflow-agents/result of the Job (on the first read, and in a loop over ended Jobs), and answers the Job state with "output_kept": false when the pod went first. The Role needs jobs list and patch

## v0.1.1 - 2026-11-13

### Fixed

* The Renovate reviewer calls the Anthropic Messages API of the model gateway (POST /v1/messages, the route of the agents), sends the effort of each call in output_config (REVIEW_EFFORT, default high), and keeps the history append only (NullConversationManager), so the model bridge carries the effort and matches each call to its conversation. MODEL_ID defaults to agents-workflows, and MODEL_GATEWAY_URL is the root URL of the gateway. The image drops the OpenAI package and adds the Anthropic SDK

## v0.1.0 - 2026-11-11

### Added

* The image of the workflow agents, from the app template: the container contract (POST /invocations and GET /ping on port 8080, with the spans flushed before each answer and no text of a run in a span), and the Renovate reviewer as a Strands agent with read tools only and one review comment for each head
* The run job: it starts the workflow agent in a sandbox of the trust domain with its providers and policy, waits for GET /ping through the port forward, sends the input in the body of POST /invocations, prints the answer, and deletes the sandbox, also on an error and on SIGTERM. The sweep deletes each run sandbox past its time limit. The image holds the OpenShell CLI 0.1.7
* The run receiver: POST /runs with a token, an agent name from the list in git, an input and the key of the run. It makes one Job from the template of that agent, changes nothing else of it, and gives back the answer. A second call with the same key gets the same run. GET /runs/{key} gives the state of a run
* The provider profiles of the Renovate reviewer (examples/providers/), the service names of the platform in the examples, and the whole run on a kind cluster in CI: the run receiver, a Job from the template, a real sandbox with its providers, the delete on SIGTERM and the sweep
