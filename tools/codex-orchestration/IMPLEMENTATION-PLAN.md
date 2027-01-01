# Codex orchestration for the WF archive
**Implementation proposal — 1 January 2027**  
Repository: [vseberlin/archive](https://github.com/vseberlin/archive), reviewed public main at [6997efb](https://github.com/vseberlin/archive/commit/6997efb099c6c6e41352ca35a09af58749b3de59).

## Decision
Keep one long-lived *senior role*, usually one interactive Codex session on the home Debian machine. Do not make the transcript the knowledge store. Fresh local and remote processes receive limited context only. Use SSH over existing WireGuard and Python's subprocess/thread pool. No queue service, database, Docker requirement, custom provider or agent SDK. Use a separate unprivileged worker account on **both** hosts; the local worker is reached by loopback SSH. This avoids giving the worker the senior account's home directory and Git credentials. Two machines increase execution parallelism, not the subscription entitlement.

### Three modes, not a hierarchy of agents
| Work | Mechanism | Placement |
|---|---|---|
| Known command, grep/count/format/checksum/test | Named deterministic recipe; no Codex call | Both |
| Interpret code, find call chain, trace failure | Fresh cheap scout, read-only CLI | Both; Hetzner preferred |
| Change a defined code scope | Fresh developer, workspace-write, detached worktree | Both |
| Verify correctness independently | Fresh reviewer, read-only, exact candidate commit | Both |
| Architecture, review evidence, integrations | Senior, persistent session | Home |

Use native local subagents for quick investigations only when convenient. They inherit the parent's sandbox and permissions and are not the mechanism for host routing or separate OS identities. No recursive delegation. Use the wrapper when isolation, host selection, durable job artifacts or usage accounting matters.

## Repository findings and integration boundaries
- [README](https://github.com/vseberlin/archive/blob/6997efb099c6c6e41352ca35a09af58749b3de59/README.md): active installed package is `src/archive_research`, separate retained `Archive-tools`, `tools/archive-preservation` and unit work-area tools. Do not refactor or execute retained accession/reconciliation jobs as a side effect of research development.
- [pyproject.toml](https://github.com/vseberlin/archive/blob/6997efb099c6c6e41352ca35a09af58749b3de59/pyproject.toml): Python 3.11+, optional web, postgres, images, vision and embeddings dependencies. Install only the worker's required extras in a dedicated environment. Never test an old editable install by accident; dispatcher sets PYTHONPATH to the assigned worktree src and root; verify import origin. For release-style qualification follow the project's wheel-based installation and pinned requirements instead.
- [.gitignore](https://github.com/vseberlin/archive/blob/6997efb099c6c6e41352ca35a09af58749b3de59/.gitignore): AGENTS.md, HANDOFF.md, handoff_CURRENT.md, local architecture notes, runtime DBs, JSON/JSONL and image data are ignored. Worker provisioning must copy an explicit reviewed AGENTS.md; never assume clone history contains the local instructions. Keep dispatcher/knowledge/logs out of public Git initially. If later adding tracked schemas, explicitly amend .gitignore for only the synthetic contract files.
- [tools/repo-guard.py](https://github.com/vseberlin/archive/blob/6997efb099c6c6e41352ca35a09af58749b3de59/tools/repo-guard.py): approved root is /home/vladimir/archive-local/source, approved branch archive/scripts, and WORKTREE_PREFIXES is empty. Detached workers would not pass the senior guard. **Do not weaken the guard or install it in worker clones.** Workers never commit/push; transfer bounded patches to senior for guarded integration. Do not use the dispatcher against senior's actual checkout.
- [assessment/codex.py](https://github.com/vseberlin/archive/blob/6997efb099c6c6e41352ca35a09af58749b3de59/src/archive_research/assessment/codex.py) already implements CLI authentication checks, pinned request hashes, retained JSONL, a final result comparison and usage reporting for approved archival assessments. Adopt these principles but leave that transport alone: engineering workers need shell tools; archival assessment workers deliberately reject them. Never use an engineering task to bypass evidence submission authorization.
- [benchmarks/baseline_checks.py](https://github.com/vseberlin/archive/blob/6997efb099c6c6e41352ca35a09af58749b3de59/benchmarks/baseline_checks.py) verifies frozen input/archive hashes and 95 grouped questions; [benchmarks/graph_comparison.py](https://github.com/vseberlin/archive/blob/6997efb099c6c6e41352ca35a09af58749b3de59/benchmarks/graph_comparison.py) verifies pinned graph/projection/policy/budget inputs and staff/replay agreement. Keep these as authority, rather than inventing a second scoring engine.
- [Web guide](https://github.com/vseberlin/archive/blob/6997efb099c6c6e41352ca35a09af58749b3de59/src/archive_research/web/README.md): project and machine TOML are private, runtime explicit, staff uses installed wheel. For synthetic test, configure new runtime and secret; never reuse live environment variables, production Postgres or authored journals. For benchmark recipe, point to a dedicated restored DB and private approved fixtures. Keep read-only scope for source originals.
- [Unified plan](https://github.com/vseberlin/archive/blob/6997efb099c6c6e41352ca35a09af58749b3de59/docs/archive-unified-codex-plan.md): 14 collections, private miss list and blind labels, shared retrieval implementation, source revision/permissions, G0 default. Preserve all those gates.
- [Latest validation](https://github.com/vseberlin/archive/blob/6997efb099c6c6e41352ca35a09af58749b3de59/docs/archive-search-validation-2027-01-01.md): Ingestion03A recovered 14 historical misses and retained 65 required abstentions (23/23 positives, 65/65 negatives). Graph on/off evidence was identical on 97 development questions; independent blind sample qualified zero. The staff median (graph off) was 76.9 ms vs 40.1 ms dated branch. Keep G0 and **hold merge**; do not treat tuned panel as blind validation.

## CLI reality check
Official documentation checked on 1 January 2027:
- [Non-interactive mode](https://developers.openai.com/codex/noninteractive/): `codex exec`, JSONL, output schema, final file, ephemeral runs, saved login. Usage at turn.completed. Explicit sandbox choice; obsolete --full-auto is no longer supported.
- [CLI reference](https://developers.openai.com/codex/cli/reference/): model, -c overrides, resume by ID. Managed --worktree currently has restrictions including incompatibility with --ephemeral and --ignore-user-config, hence use ordinary git worktree. Remote app-server support exists for certain interactive commands but not a reason to run an app-server for the simple SSH worker flow.
- [Subagents](https://developers.openai.com/codex/multi-agent/): built-in agents and custom TOML, models and effort settings; concurrency via agents.max_concurrent_threads_per_session; agents.enabled=false disables native delegation; native agents share parent permissions. Native workflows cost tokens for each agent.
- [AGENTS.md](https://developers.openai.com/codex/guides/agents-md/): layered global/project files loaded at run startup. Root-to-CWD guidance has size limits; do not put the entire project diary in it.

The available build in this workspace reported codex-cli 0.172.0-alpha.2 and its help exposed --ephemeral, --ignore-user-config, --sandbox, --json, --output-schema, -o, -m. No live paid Codex call was made here. Home/Hetzner versions and subscription model availability are not known. Use the same tested release on both, inspect help, login status and actual smoke result. Models in the template are examples (scout Luna low, reviewer/developer Sol medium); adjust to available CLI model and account allowance. Do not automatically fall back to Astra or use API keys when subscription auth fails.

## Phase 0 — installation and access isolation (operator, one-time)
1. Use existing WireGuard configuration. Do not reassign current tunnel addresses. Verify with `wg show` and SSH from home. Allow worker SSH on loopback/home LAN as needed and Hetzner tunnel interface only, not public internet. Pin SSH host keys after verifying fingerprint out of band. Dedicated worker SSH key, no forwarding. Keep senior SSH key/credentials separate.
2. On each host create dedicated unprivileged `archive-worker` account with no sudo membership, no production groups, no mount privileges and no access to senior's home. Verify all real archive backing paths and parent directory permissions; no writable alternate path, symlink, SMB share or block device. Do **not** recursively chmod/chown original holdings. Default workers are code-only with no archive path. Home deterministic benchmark account can receive a separate approved read-only snapshot, not an unrestricted original mount.
3. Clone public repo into worker-owned `~/archive-worker-repo`, do not copy senior's .git/config, hooks, work tree or credentials. Disable push at minimum:
   ```sh
   git clone https://github.com/vseberlin/archive.git ~/archive-worker-repo
   git -C ~/archive-worker-repo remote set-url --push origin disabled://no-push
   ```
   Do not grant push credentials. Workers retain local Git objects and per-job detached worktrees. Guarded integration remains on senior checkout.
4. Copy this bundle's delegate.py, AGENTS.worker.md and worker.example.json into worker's ~/archive-orchestration; copy example JSON to worker.json and set host=home or hetzner. Set codex to absolute executable path if noninteractive SSH PATH lacks it. Admin reviews local global AGENTS.md and worker instructions; add only applicable private rules. Root/jobs outside repository. chmod 700 private directories and 600 configs. Do not place originals or production configs in worker home.
5. On each worker, authenticate with normal supported CLI login, e.g. choose device login if supported; check `codex login --status` or `codex login status` per local help (repository transport uses the latter); do not copy senior auth.json over SSH or expose keys in command arguments. Keep worker auth private. Workers run only user-reviewed trusted repo code; app, plugin and hooks disabled by wrapper; no unreviewed project MCP. Review global rules and project config before running, no --trust convenience flag. Inspect strict-config support and local model selection; test agents.enabled=false actually disables delegation. --ignore-user-config does not disable OS credentials.
6. Install rg, Python 3.11+, Git, OpenSSH and selected dependencies. Prefer per-worker venv outside repo with pinned packages. Use absolute venv Python path in recipe; verify imported module path points to worktree. Do not copy production machine TOML or env. If using synthetic Django, provision isolated machine/project TOML and runtime in job area and explicitly set env in a reviewed wrapper recipe. Disable real services. For fixture-based PostgreSQL, separate database/user/socket and fresh restore per trial. Never run two writers against same private derived database.
7. Set worker home SSH aliases on senior:
   ```sshconfig
   Host archive-home-worker
     HostName 127.0.0.1
     User archive-worker
     IdentityFile ~/.ssh/archive_worker_ed25519
     IdentitiesOnly yes
     ForwardAgent no
   Host archive-hetzner-worker
     HostName <existing-Hetzner-WireGuard-IP>
     User archive-worker
     IdentityFile ~/.ssh/archive_worker_ed25519
     IdentitiesOnly yes
     ForwardAgent no
   ```
   Verify `ssh archive-home-worker true` and `ssh archive-hetzner-worker true`; host key checking stays enabled. Keep keys out of Git. Optional later forced command allowlist; initial account isolation and no sudo are non-negotiable.
8. Check disk free and available RAM; CPX32 concurrency initially two CPU jobs, one local GPU/DB benchmark. Cap ML threads at recipe level (OMP_NUM_THREADS, MKL_NUM_THREADS etc.) and use taskset/nice or systemd resource controls if required; actual machine capacity must be measured. No queue needed. Keep worker able to reach Codex service via CLI, but isolate production network endpoints and credentials. Do not expose private archive to AI without exact approval.

## Phase 1 — blocking delegation
On senior place delegate.py and task JSON locally, outside public repo. For each task, choose a full SHA that exists in each worker clone; refresh by explicit `git fetch origin` outside model tasks. Unpublished candidates: senior can create a **private** Git bundle for a reviewed code-only commit and copy to workers over WireGuard; fetch the bundle into worker repo. Do not push private material to public origin. Verify SHA before run. A missing SHA causes failure, not a fallback to HEAD.

```sh
python3 delegate.py dispatch tasks.example.json
python3 delegate.py dispatch scout-a.json scout-b.json test.json
```
Each task has base, host, role, timeout, compact prompt including acceptance; developers also explicitly list allowed paths; runners name an operator-installed recipe. The dispatcher creates a new random job ID, calls SSH (even home), sends only task JSON through stdin, waits by subprocess/ThreadPoolExecutor, and prints one bounded result array. No repeated model calls. Exit 1 if any job did not complete. Logs retained worker-side. Lock prevents overlapping batches by the same senior OS account, maximum three total, maximum two remote. A reboot or SSH loss returns unknown, not an instruction to rerun. Check existing job result or worktree after reconnect. No automatic retries. SSH keepalive plus hard worker process deadline; disconnect does not guarantee job cancellation.

Worker uses exact detached SHA and installs worker AGENTS.md. Scout/reviewer CLI sandbox read-only, developer workspace-write; deterministic runner is normal OS process under restricted worker account. Config models/policies fixed by worker operator, not task. Each CLI process starts fresh using explicit model/effort and --ephemeral. Tools run only in job worktree by convention and sandbox. Separate worktrees isolate source changes but share a worker clone's Git metadata and are not a security sandbox. Per-host config must stay out of worker tasks; do not delegate untrusted tasks/code. --ignore-user-config avoids inherited MCP/user config, but audit project rules/config and verify capabilities with smoke test. Never use --yolo.

### Result contract and artifact retrieval
Wrapper records job ID, host, role, base, status, elapsed seconds, exit code, actual model, thread ID, reported usage, patch digest (when available), compact final object. The model object contains verdict, findings, evidence, checks, limitations. JSON schema plus local type/size check, completed turn and consistent last message; no raw events in senior context. Report model claims separately from runner exit codes. A runner records zero-model exit code and named recipe; unittest-* recipes parse only recognized aggregate count/outcome. For other benchmark recipes, add a small deterministic aggregator that projects metrics + input hashes to a reviewed format. Do not ask an LLM to calculate a known score. Missing counts/invalid output fail or are unmeasured, not success.
 
```sh
# Inspect a job without a new model call. Redirect to private file if lengthy.
ssh archive-hetzner-worker 'python3 ~/archive-orchestration/delegate.py get JOB_ID result.json'
ssh archive-hetzner-worker 'python3 ~/archive-orchestration/delegate.py get JOB_ID changes.patch' > changes.patch
sha256sum changes.patch
git apply --stat changes.patch
git apply --check changes.patch
```
Compare patch SHA with result. Senior checks repo guard, branch, clean tree and base SHA. Review actual patch; never blindly apply it. Apply to senior-controlled integration candidate (or approved worktree following guard rules); test and review; only senior commits through established repo-guard workflow. No automatic merge/cherry-pick. Independent reviewer gets exact committed candidate or a verified bundle, preferably not previous worker's explanation. No private records in patch. Worktree patch limits: allowed scoped paths, no ignored files, no symlinks/binaries, <=500 KB. If legitimate tests create ignored caches, clean only confirmed generated files in job workspace or use no-cache/isolated temp output; do not disable the gate.

After integration and evidence retention, operator manually removes only disposable worktree with `git -C ~/archive-worker-repo worktree remove /exact/job/worktree`. It may refuse dirty trees; do not force until patch, result and logs saved and verified. Never run broad rm/find-delete; no automatic cleanup touches archive. Keep job logs private, establish quota/retention (e.g. 14 days after review; retain audit evidence as required). Prototype has no global disk quota or durable monitor; add only if necessary.

## Phase 2 — checkpoint senior, not worker history
Use private ~/archive-knowledge/ (or existing ignored local notes; don't duplicate truth):
- STATE.md — 1–2 pages: current commit, active candidate, project invariants, current gate, next three tasks, blockers, verified links to detailed reports.
- DECISIONS.md — append dated decision, why, evidence reference, supersedes, rollback trigger. Mark old rules superseded.
- FAILED.md — failed approach, hypothesis, precise conditions, outcome, decision not to retry unless specific new evidence.
- BASELINES.md — pointer to pinned G0/build, fixture/policy/projection/DB hashes, exact command, counts, latency and independent qualification. No answer keys in agent prompts.
- SESSION.md — senior session ID, repo/branch, last checkpoint, open job IDs/unknown status.
- Detailed public docs already serve as project evidence; don't duplicate reports. Keep private facts/identifiers in private notes.

Start senior with `codex` in approved checkout; resume with `codex resume <SESSION_ID>` (not --last across different projects). On startup explicitly read STATE.md, consult DECISIONS/FAILED/BASELINES only for relevant matter. At every accepted result, update state and decision, not a copy of worker transcript. Never fork senior conversation into workers. Before compaction/session replacement checkpoint and confirm all open jobs; retain old local session for audit. Start a new senior session when context approaches ~65%, or sooner if it repeats failed ideas, misses constraints or confuses obsolete code. New session should restate current acceptance criteria, not summarize every previous chat. Keep checkpoint small (<~2k tokens), not a 50k rolling handoff.

### Token controls
- Runner: zero LLM calls; no need to delegate trivial rg. For a known grep pattern, get count or file list, not full lines. Use capped output, path filters, no repeated broad exploration.
- Scout: cheapest supported capable model, low effort; 5 min hard timeout, initial soft usage threshold 20k input+output tokens. Summary cap 5 KB (~1k–1.5k tokens depending on language/code), prefer shorter.
- Developer: medium effort, 15–25 min hard deadline, soft threshold 60k; reviewer medium 10–15 min, 45k. Max timeout 30 min.
- Log actual input/cached input/output/reasoning usage as reported (do not double count reasoning if included in output). Cached tokens are a subset of input, not additional tokens. Compare job-series total plus senior session account usage against an equivalent direct run. `over_budget` is a post-turn signal, not a strict token cap. No reliable hard per-job subscription token ceiling assumed. Time limit is enforced by subprocess group kill; escaped grandchildren may require OS supervisor cleanup. No automatic retry or model upgrade.
- Use one scout for related queries instead of three identical calls. Fan out only independent work. On failure inspect evidence first; delegate one targeted follow-up if it saves more than it costs. Measure tokens and wall clock; fewer senior tokens alone does not prove lower total cost.
- Stop launching workers if quota/rate-limited; second host does not change subscription limits. Do not rotate accounts or keys.

## Phase 3 — first useful real cycle
1. Freeze exact current approved baseline and candidate. Keep date/ID constraints and graph-off baseline. On Hetzner: scout A traces repeated extraction/normalization and candidate SQL read amplification; scout B independently audits permission/revocation and staff/replay parity, both code-only. On home: deterministic synthetic regression runner with isolated fixtures.
2. Senior compares findings with latest dated validation. The measured candidate gained 14 historical misses while all 65 abstentions held, but latency regressed and blind validation remains unqualified. Do not reopen tuning merely because agents propose more regex.
3. Delegate one scoped developer fix only if evidence shows the mechanism. Record target files, expected regression tests, no change to rank/permission invariants. Require unchanged ordered citations on approved controls and latency measured on same hardware+fixture version. Do not compare home wall clock directly with Hetzner wall clock.
4. Integrate patch privately and run independent reviewer and deterministic tests. Home handles private restored DB and approved models; Hetzner runs synthetic regressions or prepared sanitized code-only checks. The independent panel stays blind; no use of private answer key in worker prompt. Report exact test skips, failures, metrics, and input hashes. Hold merge until existing unified plan's gates are satisfied.

## Rollout acceptance / verification
- Offline: `python3 -m unittest -v test_delegate.py` (7 tests shipped; passed here using temporary repo and fake Codex, no calls). Exercise wrong SHA, read-only worker violation, unknown transport, corrupt result and missing auth manually in actual installation.
- Both hosts: check installed version, login, config syntax and selected models; run deterministic search-map, then one real cheap scout against the same SHA. Verify usage, final schema equality, no nested agent, no raw trace in senior, same base, private logs, no source modification. Validate that the worker cannot read or write originals (without modifying archive): inspect effective permissions/mount paths with administrator, test ability using a **separate disposable sentinel** in an equivalently protected test directory, not actual holdings. For any approved source read-only mount, independently verify all alternate paths inaccessible and mount is ro. Worker no sudo.
- Start 2 scouts remote and 1 deterministic local; one invocation returns 3 statuses after OS wait. Disconnect test with disposable tasks; unknown must not trigger retry and job is inspectable. Verify process timeout with a deliberately sleeping command. Account for worker quota/disk.
- Test developer scope and patch round-trip without main changes; independent runner against exact candidate. Check invalid paths, symlink and ignored data changes, stdout/JSON limit and private log permissions. Confirm no push credential and guard active on senior.
- Benchmark an actual bounded cycle against previous single-session approach: senior context growth, total CLI reported input/output (cached separated), wall time, pass/fail and human review time. If no gain, reduce number of LLM workers, not safeguards.
- Only after these pass put AGENTS senior addendum in existing ignored local AGENTS.md and use routinely. Native scout TOML optional; place in ~/.codex/agents if desired and set agents.max_concurrent_threads_per_session=3 in senior config. Native scout is instructed read-only, not independently sandboxed. Keep wrapper as default for large/remote tasks.

### Scope and limitations
This is a proposal and prototype, not a deployed system. The public repo was inspected, private ignored AGENTS/HANDOFF, hosts, WireGuard, account/model entitlements, local dependencies, private benchmark fixtures and runtime are unavailable. No GitHub writes or server changes. The example recipes require verification in your environment; the unittest-assessment example uses the existing offline test file and is not qualified here against the live repo/deps. No live paid worker invocation or SSH integration test was performed. The code does not enforce a hard token cap, system-wide CPU/memory/disk quota, authenticated job transport beyond normal SSH, or durable scheduling. It is not a malicious-code sandbox; trusted code and OS isolation are required. If SSH disconnects, operator checks job before retry. Add a systemd user unit and persistent job queue only if interrupted overnight jobs become a concrete problem. The prototype deliberately fails closed on malformed reports/scope violations rather than silently repairing them.
