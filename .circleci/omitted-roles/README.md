# Omitted role parameters (#5586)

The `test-deploy` workflow runs the bare public `ansible-lint/execute` step on four inputs. Each input runs once on `ansible-lint/default` and once on `ansible-lint/python` after the public `install` step.

| Input under `tests/fixtures/omitted/` | Expected installation and resolution |
| --- | --- |
| `external` | The playbook references the role pinned in `roles/requirements.yml`. Only lint installs it, into the isolated cache. |
| `self` | The scenario uses the name declared in the checkout's role metadata. Ansible resolves the symlink from the cache back to the checkout. |
| `scenario` | The public Orb step installs the role pinned in `molecule/default/requirements.yml` before lint starts. The scenario resolves that installation. |
| `none` | Ansible Lint checks the playbook. Galaxy performs zero role installations. |

## Fixed inputs

`inputs.json` records each source path, Git tree, standalone commit and expected playbook. CI takes the tree from the actual Orb checkout, reproduces the parentless commit using fixed authorship, date and message, then checks it out into an empty working directory. The receipt records both the public Orb commit containing the input and the standalone commit that lint actually inspected. The latter can be reproduced locally from the public tree. This gives each case its own Git project root.

## Evidence

* `omitted-pack` verifies the ordinary setup workflow's injection artifact against both pack reports and the actual continued configuration. It retains the exact `orb.yml` bytes, the tracked `caller.yml`, their SHA-256 values and the compiled image digest for each job.
* Each case records the environment and search directories immediately before the real argument-free lint invocation. An observer in the disposable job's active Python installation records Galaxy arguments, the selected project and cache, inspected files and the syntax check's resolved role. The shell records and returns the real lint exit code. The verification step removes both observers.
* Each job keeps its raw events and evidence under `omitted-roles/`, including what was available if a check failed. The `omitted-results` job requires eight successful jobs from the same workflow. Its `omitted-results/` artifact contains all eight receipts, `summary.json`, `caller.yml`, `orb.yml` and `pack.json`.
* For the two scenario controls needed in #5590, use `scenario-controls.json` from that aggregate artifact. It identifies the candidate, caller and pack hashes, fixed inputs, job URLs and exact Galaxy invocations for both routes.

If either standard route cannot reproduce the expected resolution, inspect that job's raw events and return the finding to Phase 1 before adopting the result.
