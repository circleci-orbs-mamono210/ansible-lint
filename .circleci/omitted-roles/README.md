# Standard dependency and lint checks

## 3.0.0 preparation (#5622)

The integration branch keeps the 2.1.0 workflow active until #5624. The v3
plan has **16 independent jobs**, one per input on each default image.
The routes are `ansible-lint/default` and `ansible-lint/python` followed
by the public `ansible-lint/install`. Each calls `- ansible-lint/execute`
once, with no arguments.

| Input | Expected installation and resolution | Real lint exit |
| --- | --- | --- |
| external | Lint installs the declared `mamono210.epel` into its isolated cache and resolves it there. | 0 |
| self | The cache symlink for `mamono210.omitted_self` resolves to the input checkout. No Galaxy install. | 0 |
| scenario | The Orb installs `mamono210.scenario_epel` before lint and the scenario resolves that copy. | 0 |
| none | No Molecule directory or role installation. | 0 |
| mixed | The Orb installs `fixture_molecule_epel` first. Lint installs `fixture_playbook_epel` in its cache. The playbook resolves both distinct copies. | 0 |
| preinstall | A separate consumer step installs `mamono210.epel` after tool setup. Check that copy before lint. The pinned lint stack also installs and resolves its own isolated copy. | 0 |
| normal | Check the standalone `playbook.yml` without diagnostics. | 0 |
| negative | Require exactly one `name[missing]` on line 6 of `playbook.yml`, as recorded in `tests/negative-expected.json`. | 2 |

### Inputs and observation

The source tree, parentless commit and target playbook for the first four
cases come from `tests/fixtures/omitted/inputs.json`. The other four use
`standard-inputs.json` in the same directory. The inputs reuse the tracked
`playbook`, `omitted/external`, `normal` and `negative` fixture directories.
For `mixed`, the standalone tree omits the legacy `.ansible-lint` file so
`project_dir` cannot force the answer. The original regression stays intact.
The Git worktree must start clean. Each input gets its own project root,
home and cache in its own disposable job. Paths may repeat across containers.

All external and scenario declarations pin the public `ansible-roles-mamono210/epel`
repository at `747af654d2a2e05c1cfabce9c0b79b2a1eae3650`. Check the source
and revision that Galaxy actually installs and the path selected by the
target playbook's syntax check. A successful invocation alone cannot prove
installation. The consumer step runs `ansible-galaxy install -r roles/requirements.yml`.
Its process and time interval identify the independent placement before
the public step. The observed second fetch in this case describes the fixed
tools only. The public contract does not guarantee reuse.

At lint startup, `ANSIBLE_HOME`, `ANSIBLE_LIBRARY`, `ANSIBLE_ROLES_PATH` and
`ANSIBLE_COLLECTIONS_PATH` must all be absent. Empty values and missing
observations fail. The observer records those states, effective configuration,
search paths, cache contents and real paths before and after lint. It leaves
the paths unchanged. The runtime may create its own isolated search path.

The shell writes the real process status to `lint-exit`. Only the negative
test uses the verifier's verdict for the testing step after recording the
status. The Orb always runs the real argument-free command. The verifier
requires both exit 2 and the exact final diagnostic. All other jobs require
exit 0 and no findings. The cleanup step removes both temporary observers.

### Integration and local verification

Run these offline checks from the repository root with Python and PyYAML.

```bash
python3 -B -m unittest discover -s .circleci/omitted-roles -v
python3 -B .circleci/test-runtime-regression.py -v
python3 -B .circleci/omitted-roles/evidence.py plan
```

The last command prints the prepared command, job templates and workflow
entries. It never submits a pipeline. Keep the existing `omitted-pack` producer
and `verify-omitted` command. At integration use `--target-release 3.0.0` for
`evidence.py pack`, `check.py prepare`, `evidence.py aggregate` and
`runtime-regression.py`. The preview includes the prepare option and the
conditional `check.py preinstall` step. Only the two preinstall jobs use it.

The producer binds the continued caller and the injection member to the
pack job, image and pipeline. The collector replays every receipt from its
trace, snapshots, status and input identity and matches it to the actual
workflow job. It saves all 16 receipts, `summary.json` and the two
scenario-only runs in `scenario-controls.json`. The shared observer and
probe hashes are recorded in each receipt and both summaries. Use the
same files and commit when building the consumer ZIP in #5623.

The 12 retained execute regression jobs and four executor/install checks
remain separate. In particular `normal-test`, `negative-test`,
`python-install-test` and `python-negative-test` cannot substitute for the
four standard normal/negative runs. Resource class and custom-image
regressions expect only scenario installation before lint. The six old
flag-success jobs retire at integration.

## 2.1.0 compatibility (#5586)

With no target option the current caller keeps its four original inputs
on two routes, eight successful jobs and two scenario controls. These use
the old pack evidence names and all expect lint exit 0. The default mode
continues to support the existing release graph. It supplies no v3 result.
