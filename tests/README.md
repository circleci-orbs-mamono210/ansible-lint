# Ansible lint Orb integration tests for 3.0.0

Use [contract §25](../docs/python-install-contract.md#25-public-contract-for-300)
for this release. The [earlier release checks](#earlier-release-checks)
describe their own versions. Run the commands below from the repository root.

## Two supported calls

The [default example](../src/examples/example.yml) and
[Python example](../src/examples/lint-with-install.yml) give the following
configuration for consumers once 3.0.0 is published. In CI, orb-tools 12.5.0
injects the candidate from this commit in place of the Registry reference.

```yaml
version: 2.1
orbs:
  ansible-lint: orbss/ansible-lint@3.0.0
jobs:
  lint-default:
    executor: ansible-lint/default
    steps:
      - checkout
      - ansible-lint/execute
  lint-python:
    executor: ansible-lint/python
    steps:
      - checkout
      - ansible-lint/install
      - ansible-lint/execute
workflows:
  verify:
    jobs:
      - lint-default
      - lint-python
```

Both calls show the tool versions, install each matching
`molecule/*/requirements.yml` and run `ansible-lint` without arguments.
The Orb returns the actual exit code. Lint resolves declared external roles
and namespaced references to the checkout under the conditions in §25.2.
When a separate task needs an earlier installation, the consumer runs it
in its own step after tool preparation and before `execute`.

## Offline checks

The commands below use Python 3 with PyYAML, Git, Bash, jq, Mike Farah's yq v4, tar and
`sha256sum`. These checks use local fixtures and controlled test inputs.

```bash
set -eu
python3 -B -m unittest discover -s .circleci/omitted-roles -v
python3 -B -m unittest discover -s .circleci/short-name -v
python3 -B .circleci/role-handoff/test_verify.py
python3 -B .circleci/test-negative-test.py
python3 -B .circleci/test-runtime-regression.py
python3 -B .circleci/test-validate-execute-config.py
python3 -B .circleci/test-release-gate.py
bash .circleci/test-compare-baseline.sh local "$(mktemp -d)" 3.0.0
```

The comparator suite checks the [prototype](fixtures/v3-prototype/README.md)
against its build record. The positive fixture comes from the saved archive.
The comparison policy comes from a separate
[list of approved changes](baseline/expected-differences-2.1.0-to-3.0.0.json).
For example, changing only an expected step name or dropping the script's
last newline in that list must fail with the archive held fixed. Reserve
the prototype for preliminary checks. Both CI pack jobs must still verify
their own archives.

## Pipeline and evidence

A branch run has five jobs in [lint-pack](../.circleci/config.yml) and
39 in [test-deploy](../.circleci/test-deploy.yml). A production tag adds
`orb-tools/publish`. Only that job uses the publishing context. No test
requires a dev publish.

| Workflow | Required jobs | Count |
| --- | --- | ---: |
| `lint-pack` | `orb-tools/lint`, `orb-tools/pack`, `orb-tools/review`, `shellcheck/check`, `orb-tools/continue` | 5 |
| `test-deploy` | `orb-tools/pack`, `validate-execute-config`, `verify-execute-config-evidence` | 3 |
| `test-deploy` | `omitted-pack`, 16 standard jobs, `omitted-results` | 18 |
| `test-deploy` | 12 execute regressions, four executor/install checks, `runtime-regression` | 17 |
| `test-deploy` | `release-gate` | 1 |

### Injection and publication packs

Each `orb-tools/pack` job reads `./orb.yml` from its own
`dist/orb_source.tar.gz`. Keep both jobs' `packed-orb-structure` artifacts.
Use `injection` for `<purpose>` in setup and `publication` in continuation.

| Step | Evidence | Acceptance |
| --- | --- | --- |
| `verify-packed-orb.sh` | `<purpose>.json`, `orb-<purpose>.yml` | The final step runs exactly `ansible-lint`. Only `command` and an optional string `name` are allowed in that run. |
| `test-compare-baseline.sh` | `baseline-self-test-3.0.0-<purpose>.json` | All 39 cases in `bash .circleci/test-compare-baseline.sh --v3-plan` have their expected results. No failures or skips. |
| `verify-packed-baseline.sh` | `baseline-3.0.0-<purpose>.json` | The preceding self-test belongs to this job, pipeline, commit and purpose. The comparison ran and returned `adopted-differences`. |
| `verify-packed-install.sh` | `install-<purpose>.json` | The embedded install script, fixed tool set, default Python image and direct Docker job match their sources. |

The [identity record](baseline/orbss-ansible-lint-2.1.0.json) selects the
[2.1.0 Registry source](baseline/orbss-ansible-lint-2.1.0.yml). Verify its
size and SHA-256 before comparison. Require exactly the executors `default`
and `python`, commands `execute` and `install`, and no public jobs. Compare
all four definitions. Only four paths in `commands.execute` may differ.
The mappings `parameters` and `steps[2].run.environment` disappear in full.
The `steps[2].run.name` and `steps[2].run.command` values change. Every
observed change must match the list in both directions, including types,
order in sequences, spaces and final newlines. A key present with a null
value fails an absence check.

Compare the two YAML files byte for byte, including the final newline.
Record each archive's own hash separately. Check the Orb description and
both examples separately from the four definitions.

### Configuration processing

`validate-execute-config` checks the publication report, archive and member
hashes from its workspace, then embeds that member in 14 isolated consumer
configs. It submits each config to CircleCI's `POST /api/v3/configs/compile`
over anonymous HTTPS. Rejected inputs stay outside the running continuation.

| Input | Cases | Required result |
| --- | ---: | --- |
| Bare `execute` on each standard path | 2 | Both compile. The expanded steps include one execute sequence and no removed environment variables. Only the Python path runs `install`. |
| `molecule_role_test` or `molecule_playbook_test` alone | 4 | Reject each key with both `true` and `false`. |
| Both underscore keys | 4 | Reject every boolean pair, including two explicit `false` values. Record the returned diagnostics. |
| `molecule-role-test` or `molecule-playbook-test` alone | 4 | Reject each earlier spelling with both boolean values. |

Require a compiler rejection for the supplied undefined arguments before
any job starts. For a pair, check both names in the diagnostic once each,
regardless of order. Transport errors, authentication failures and unrelated
syntax errors fail the check. Keep the inputs, compiler responses,
successful expansions and `execute-config-summary.json` under
`execute-config-evidence`. The separate `verify-execute-config-evidence`
job checks the same archive and replays all 14 results from the saved
files. It writes `confirmed-execute-config.json` for the release checks.

### Standard runtime checks

Run each input once per default image. The two job names are
`omitted-default-<input>` and `omitted-python-<input>`. Each job starts
with an independent, clean Git project root. Keep lint dependency
installation enabled and the sources reachable. At lint startup,
`ANSIBLE_HOME`, `ANSIBLE_LIBRARY`, `ANSIBLE_ROLES_PATH` and
`ANSIBLE_COLLECTIONS_PATH` must all be unset. An empty value or a missing
observation fails verification.

| Input | Expected observation | Lint exit |
| --- | --- | ---: |
| `external` | Lint installs the pinned external role and resolves it from its cache. | 0 |
| `self` | The namespaced role resolves to this checkout with zero self installs. | 0 |
| `scenario` | The Orb installs only the scenario role before lint. | 0 |
| `none` | No role installation. | 0 |
| `mixed` | The Orb installs the scenario dependency, then lint installs the distinct playbook dependency. | 0 |
| `preinstall` | A separate consumer step installs the external role before execute. Verify the installation and lint's actual resolution independently. | 0 |
| `normal` | Lint processes the standalone playbook with no findings. | 0 |
| `negative` | Exactly one `name[missing]` at `playbook.yml:6`. | 2 |

Use the [standard input records](../.circleci/omitted-roles/README.md)
to check installation source, revision, order, effective settings and
resolved paths. `omitted-results` checks all 16 job identities and receipts
and saves `summary.json` and `scenario-controls.json`. The latter carries
the two scenario results into the regression checks.

### Independent runtime regressions

`runtime-regression` checks 12 execute reports and the four executor/install
job results. Its `runtime-regression/runtime-regression.json` identifies the
commit, pipeline, workflow, injection YAML, job URLs, report hashes,
installations and actual lint results. Recheck the scenario controls against
the same workflow's two original receipts. The regressions have separate
fixtures and environment settings and cannot replace any standard job.

| Default job | Python job | Required outcome |
| --- | --- | --- |
| `normal-test` | `python-install-test`, `python-direct-docker-test` | One playbook processed, no dependency installation, exit 0. Python jobs also carry a `.python-version` probe. |
| `negative-test` | `python-negative-test` | Exit 2 with the single expected violation at `playbook.yml:6`. Keep the raw output and all attempts. |
| `resource-class-test` | `python-resource-class-test` | Explicit `medium` class, scenario installation before lint, external role installed by lint, exit 0. |
| `custom-image-test` | — | A separate pinned image passes the same playbook dependency checks and lint. |
| — | `python-molecule-test` | Only the scenario dependency is installed, exit 0. |
| — | `python-install-first-test`, `python-reinstall-test`, `python-pip-settings-test` | Check installation before checkout, reuse and ignored pip settings respectively. The plain fixture exits 0. |

The four jobs without `execute` are `python-executor-test`,
`python-failure-test`, `python-explicit-image-test` and `default-install-test`.
See [Python and install checks](#python-and-install-checks) for the
individual checks and failure cases.

The resource-class and custom-image regressions use
[the playbook fixture](fixtures/playbook/). Its `.ansible-lint` sets
`project_dir: .` to keep the project and cache rooted in the copied
fixture outside the repository. The `mixed` standard job omits that file
and uses a clean Git root. Both aliases pin epel to
`747af654d2a2e05c1cfabce9c0b79b2a1eae3650`. Check the installed revisions
and actual Git archives. The scenario role `fixture_molecule_epel`
must appear in `~/.ansible/roles` before lint. The external role
`fixture_playbook_epel` must appear in the project's `.ansible/roles`
during lint. A collection listing is a read-only query.

### Release gate and consumer checks

1. Check the setup review in `naming-review/release-review.json`. RC010
   must pass on branches and tags. RC011 must be skipped on a normal branch
   and pass on the production tag. Both examples must reference exactly
   `orbss/ansible-lint@3.0.0`.
2. Inspect `release-gate/release-gate.json`. The candidate must descend
   from the adoption commit
   `c2f8624f7d93be8715f62e666bd068892af2de6c` (#5620, journal 11700).
   Check the contract, Registry source, identity record and expected
   differences against the adopted bytes and SHA-256 values. Preserve
   the commit through integration and repeat the checks on `main`.
3. Review `tag-checks.json`. The gate compiles the actual setup and
   injected continuation for `v3.0.0` without publishing. Verify the
   dependencies, tag filters, argument-free execute steps and absence of
   the old environment variables. Each missing, failed, unrun, skipped
   or filtered prerequisite must prevent publication.
4. For the independent epel checks, use `short-name/epel-5587.zip` from
   **this pipeline's omitted-pack job**. The ZIP must embed the ordinary
   injection member exactly once. The job runs `.circleci/short-name/bundle.py`
   with `--target-release 3.0.0`. Check the shared observer and probe hashes
   in the gate's `epel-source.json` against the #5622 handoff. Repeat the
   content and observation checks if either changes. Follow the
   [six consumer runs](../.circleci/short-name/README.md) on the same
   consumer revision. Verify the four name controls separately from the
   two consumer installation checks. ZIP creation alone proves no consumer
   outcome. A separate Molecule run is outside the release conditions.
5. For #5630, verify the complete final `main` candidate, including the
   migration documentation, with matching Orb and consumer evidence.
   Obtain explicit human approval for that SHA before tagging. If it
   changes, rerun the checks and obtain fresh approval.
6. On the production tag, `orb-tools/publish` checks the publication
   comparison, compiler confirmation and gate receipt against the actual
   tag, commit, pipeline, workflow and pack before publication. After
   release, compare the Registry source encoded as UTF-8 with both tag
   jobs' YAML files byte for byte. Record the three sizes and SHA-256
   values, tag, commit, pipeline and job URLs.

## Negative regression observer and self-tests

`negative-test.py prepare` resolves the real executable before adding its wrapper
to PATH through `BASH_ENV`. Every job gets a new evidence directory/run identifier.
The real executable inherits the caller's environment. The observer adds no
linter options or output-format/lint environment overrides. Version requests are
forwarded with their status. Unexpected arguments fail. The no-argument call
records raw stdout/stderr/status. Only the exact expected exit and complete
output in `negative-expected.json` produce wrapper exit 0.

The expected real result for the pinned default image is exit 2 and one
`name[missing]` violation on line 6 of `playbook.yml`. Every nonblank output line
must match the expected multiset for its stream. The stdout lines identify the
rule, message, file, line and task. The stderr lines are the fatal-count notice,
ignore-documentation hint, summary heading, one rule-count row and exact final
failure/file/profile summary. The exact two-line Python 3.14.10 HTTP-304 cleanup warning observed in CI #454
is separately classified when present once. ansible-lint's schema updater treats
HTTP 304 as unchanged. Python warns while closing that response during garbage
collection. The original output is retained and `verification.json` records the
notice ID, count and text.

CI [#492](https://circleci.com/gh/circleci-orbs-mamono210/ansible-lint/492), on
`85d8f99fa76ad792b99b909736a37c717c9766a3`, retained the same fixture, real exit 2
and one expected finding. It also emitted two additional stderr lines.

- `<unknown>:1: SyntaxWarning: invalid decimal literal`. Only that exact line
  is classified, at most once, alongside the complete expected lint result.
  Its internal emitting call site is unknown. A local run using
  extracted image Python/packages did not reproduce it. This narrow observation
  does not establish that SyntaxWarning generally is harmless.
- The ansible-lint new-release announcement. The observer accepts only the known
  complete format, from the measured `26.10.1` to a newer numeric stable version,
  with the exact `pip3 install --user --upgrade ansible-lint` instruction.
  The observer records the notice and leaves the image unchanged.
  A pinned binary can query the latest-release service, so notification text can
  change while the image digest remains fixed.

Each of these three notices is independently optional and recorded with its ID,
count and original normalized text. Every required lint-summary line remains
mandatory. Other HTTP statuses, warning locations/messages, partial/repeated
notices, multiple release announcements, extra errors or files are rejected.
No warning suppression or linter argument/environment change is used.
Only ANSI SGR colours, OSC-8 hyperlink delimiters, blank lines, surrounding
whitespace and display order are normalized. Unknown terminal controls fail.
Counts are retained, so duplicate violations cannot disappear during comparison.

The following step rechecks the raw outputs and demands exactly one version call
and one no-argument lint call, completed records and the current run identifier.
Missing, incomplete, stale or additional invocations fail.

The negative job first runs `.circleci/test-negative-test.py` against these same
implementation files in child processes, substituting only a controlled linter
stub. It verifies unexpected success, other exit codes, incorrect/mixed/unknown
output, missing records and additional calls, plus a passing control and version
status propagation. Only the subsequent real-linter run supplies lint evidence.

The real negative run's final CircleCI step succeeds because the observer accepts
the expected failure. This measures the linter's exit code. Both pack jobs
check product exit propagation separately.

## Python and install checks

These checks retain the executor and install coverage from #5536, #5537
and #5539. The eight Python execute regressions use the public installation
step. The four checks without execute cover these additional conditions.

| Job | Expected result |
| --- | --- |
| `python-executor-test` | The verified image starts with the prerequisites for installation (P0 to P11). |
| `python-failure-test` | The production script fails as expected in seven controlled environments. |
| `python-explicit-image-test` | The image parameter reaches the job. The script rejects an unverified interpreter. |
| `default-install-test` | The script rejects the default executor and preserves its existing tools. |

### Checks T0 to T18

`.circleci/check-python-install.py` runs in three phases called `before`,
`after-install` and `after-execute`. It runs with the
verified interpreter by its absolute path and `-I`. The case names the
fixture and what `execute` must call (`CASES` in that file).

| Check | Step | Requirement |
| --- | --- | --- |
| T0 | before | The checkout is this pipeline's revision |
| T1 | before | The fixed information in `src/scripts/install.sh` equals `python-install-lock.json` and names the verified interpreter |
| T2 | before | A clean job has no managed environment, no `ansible*` command on PATH, no publishing token and an empty working directory |
| T15 | before | The container has the memory limit of the configured resource class |
| T3 | after-install | The state record is complete and names this Orb, the fixed set, and the interpreter |
| T4 | after-install | The managed environment is outside the working directory and the checkout |
| T5 | after-install | The installed distributions equal the fixed set plus the recorded bootstrap distributions |
| T6 | after-install | Every exposed command resolves to the command directory of the managed environment, which holds nothing else |
| T7 | after-install | The four direct commands run from the managed environment and report the recorded versions |
| T8 | after-install or after-execute | A traced lint starts only recorded run-time CLIs, and each resolves inside the managed environment |
| T9 | after-install | `python`, `python3`, `pip`, and `pip3` resolve as before `install` |
| T10 | after-install | `install` changed only PATH for later steps via one export line in `BASH_ENV` |
| T11 | after-install | The working directory, its `.python-version`, and the pyenv version file are unchanged |
| T16 | after-install | In the home directory `install` added only the managed environment and changed nothing else |
| T12 | after-execute | The real `execute` made exactly the expected calls in order, each through the managed environment |
| T13 | after-execute | The final lint processed the real files with no violation, or failed with exactly the expected violation (case `negative`) |
| T14 | after-execute | The fixture, the state record, and the installed distributions are unchanged |
| T17 | after-execute | Exactly the expected roles are installed at the pinned revisions, from the expected repositories and commits |
| T18 | after-execute | For `negative`, the expected result matches the default executor's expected result |

- T8 runs after `install` where the lint must pass without dependencies
  (`normal`, `plain`). In the other cases it runs after `execute`, because the
  roles must exist first, and in the case `negative` it must end with 2.
- T15 compares the memory limit that the container shows
  (`/sys/fs/cgroup`). The CPU quota is recorded and not compared, because
  CircleCI can grant more than the cores of the class.
- T16 compares entry types, file sizes and modification times below
  the home directory before and after `install`. In
  `python-install-first-test` nothing of this repository exists before
  `install`, and the checkout that follows adds `~/.ssh`. Two inline steps
  therefore list the home directory with `find`, directly before and directly
  after `install`, and T16 compares these two lists.
- T17 reads `meta/.galaxy_install_info` and the Git archive record of
  `record-evidence.py`, as `integration-test.py` does on the default executor.
  In the cases `plain` and `negative` it requires that no role was installed
  and no archive was fetched. In `normal`, T17 is absent because T12 already
  requires that `execute` made no dependency call.
- The `plain`, `negative` and `molecule` regressions use an isolated
  `ANSIBLE_ROLES_PATH`. The `normal` and `resource-class` cases leave it
  unset. In the latter, T17 verifies separate observations of the two roles
  before and after lint.

### Executor checks P0 to P11

`python-executor-test` checks the revision and pinned image reference (P0,
P1), platform, Bash and Git (P2–P4), interpreter path, version, pip and
virtual environment (P5–P8). It checks the initial absence of Ansible tools
on PATH, home directory access and interpreter selection in the presence
of a project `.python-version` file (P9–P11). Match the configured digest
against the actual job's Spin up environment log.

### Failure cases and what the test replaces

CircleCI stops at a failed step. To inspect failures, the test runs the
candidate's production install script through
`.circleci/check-install-script.py` using the same shell as the public
step. Both pack jobs verify that the packed command matches this file.

```text
/bin/bash -eo pipefail /tmp/ansible-lint-orb-source/src/scripts/install.sh
```

Each failure must return 1, print one failure line of the expected
category and state that no command was published. Check that `BASH_ENV`
and command resolution are unchanged and no success message appeared.
Tests expecting a successful installation use the public step.

| Scenario (job) | Contract | Set up by the test | Expected category |
| --- | --- | --- | --- |
| `existing-command` (failure) | E6, F3 | A directory with an executable named `ansible-lint` first on PATH of the script's process | `existing-command` with the tool left untouched |
| `not-writable` (failure) | F5 | Mode 0555 on the home directory during the run | `permission` |
| `location` (failure) | F14 | The home directory as current directory | `location` |
| `no-bash-env` (failure) | F15 | `BASH_ENV` removed from the script's process | `publish` |
| `no-venv` (failure) | F4 | The `ensurepip` module of the verified interpreter hidden during the run | `virtual-environment` |
| `index-unreachable` (failure) | F9 | Standard proxy variables point to `127.0.0.1:9` with no pip setting | `download-or-install` with a directory lacking a state record |
| `foreign` (failure) | F6 (S3) | Reuse the directory left by the scenario before | `foreign-environment` with the directory preserved |
| `changed-distribution` (reinstall) | F7, F11 (S2) | The version in the metadata of one installed distribution | `inconsistent-environment` with the altered state preserved |
| `missing-cli` (reinstall) | F7 (S2) | `ansible-config` moved out of the command directory | `inconsistent-environment` with the altered state preserved |
| `unverified-image` (explicit image) | E5, F2 | The image lacks the interpreter at the verified path | `interpreter` |
| `default-executor` (default) | E7 | Use the default image | `interpreter` or `existing-command` with the same tool versions afterwards |

For successful installs, `reinstalled` compares the environment after
the second **public** `install` with the first (F8). `consistent` runs the
script once more to read its output. `pip-settings` reads the output for the
names of the ignored settings and requires that no test value appears (F12).

The script checks the interpreter before it looks for existing commands. On
the existing default image the interpreter path is missing, so the expected
category of `default-executor` is `interpreter`. The evidence records the
category (`rejected_by`). F3 itself is measured by `existing-command`.

`no-venv` moves the module directory aside and puts it back. A directory of
an image layer cannot be renamed on the overlay file system of a container,
so the test copies it with modification times preserved and removes the
original temporarily. The evidence names the method. If the module cannot be hidden, the scenario
fails. F4 is never reported as measured without a run.

### Measured and structural

| Kind | Items |
| --- | --- |
| Measured through the public step | F8 (second install), F12, F13, E2, E3, non-default resource class |
| Measured through the production script | E5/F2 (missing path), E6/F3, E7, F4, F5, F6, F7, F9, F11, and in addition F14, F15 |
| Structural only | F1 (platform), F2 for an interpreter of another version at the same path, F10 (dependency resolution, withdrawn release, other network failures). F9 is the one representative measurement of an unreachable index |

### Executor settings and images

- T15 checks memory limits for the default class and `medium`.
  Match the class and image reference with CircleCI's job details.
- `python-explicit-image-test` passes `image: cimg/python:3.13.18` and
  checks that the verified interpreter path is absent. This image is
  outside the verified set in `python-image-lock.json`.
- Both pack jobs require `python-direct-docker-test` to name exactly the
  reference in `python-image-lock.json`.

### Comparing the two paths

Python lives under `/usr/local` in the GHCR image and under
`/home/circleci/.pyenv/versions/3.14.10` on the Python executor.
The release notice can include `pip install --upgrade ansible-lint`
in a virtual environment or `pip3 install --user --upgrade ansible-lint`
on the default path. Each observer checks its own expected notice.

`python-install-test` includes the probe file, so lint processes one
of two files encountered. The job leaves `ANSIBLE_ROLES_PATH` unset.
Without a project marker, ansible-lint 26.10.1 uses `/` as the project
directory. It can warn about `/.ansible` when the user cannot write there.
The standard input jobs each supply a Git project root.

### Evidence

| Artifact | Jobs | Content |
| --- | --- | --- |
| `python-executor-evidence` | `python-executor-test` | P0 to P11 |
| `python-install-evidence` | The eight execute regressions using `check-python-install.py` | `python-install.json` with case, commit, job URL and observations, plus the three phase files |
| `install-script-evidence` | Reinstall, pip settings, failure, explicit image, default | One file per scenario with setup, exit code, output, failure line and checks |
| `packed-orb-structure` | Both pack jobs | `install-<purpose>.json` with packed command, fixed set, default Python image and direct Docker job reference |

## Images and comparison scope

The default image/version record remains `image-lock.json`. Its recorded
comparison image and selected image have the same manifest digest and
`linux/amd64` platform. `image-comparison.json` records why an additional
image-difference comparison is omitted, using the public 0.0.3 source comparison
from #5500 / journal 11078. Setup checks these identities remain consistent.
Current tests use the pinned references. The 0.0.3 comparison is historical.

`tests/custom-image-lock.json` identifies the separate image used for
`custom-image-test` with Python 3.14.3, Ansible package 13.4.0, ansible-core
2.20.3 and ansible-lint 26.1.1 on linux/amd64. The job checks the recorded
versions inside the container. Match the configured reference to the
job's Spin up environment log to verify the image that ran.

Each default execute regression job stores `image-and-repository-evidence`
and `integration-evidence`. The negative job also stores `negative-evidence`
and its self-test log. Record the candidate commit, job URLs and results,
actual image references and platforms, fixture hashes, installed revisions
and both pack checks.

## Earlier release checks

The remaining sections describe the named releases only. Use the matching
tag's checkout when reproducing an earlier run. Its job names, arguments,
report schemas, versions and publication rules apply only to that checkout.
For the 2.1.0 flag matrix, runtime jobs and four-run consumer decision, see
[the 2.1.0 test guide](https://github.com/circleci-orbs-mamono210/ansible-lint/blob/111101f9cf9b8df0dc9c4e556a68abac115d4839/tests/README.md).
The 3.0.0 continuation removes the six positive flag jobs and the
branch-specific pack producer. The 2.1.0 decision cannot authorize 3.0.0.

## Historical v2.1.0 pack comparison (#5588)

Each ordinary `orb-tools/pack` job runs the 2.1.0 self-test, then compares
its own `dist/orb_source.tar.gz` member `./orb.yml` with the 2.0.0 Registry
source adopted in #5584. The record binds that source to the 2.1.0 empty
difference list. Both executors (`default`, `python`) and both commands
(`execute`, `install`) must match in full, and the set of public jobs must be
empty. See [contract §24.4](../docs/python-install-contract.md#244-comparing-the-two-packs-for-210).

In each job's `packed-orb-structure` artifacts, open
`baseline-self-test-2.1.0-<purpose>.json` for the individual cases and
`baseline-<purpose>.json` for the subsequent archive comparison.
`<purpose>` is `injection` in setup and `publication` in continuation.
The second report identifies the first by SHA-256 and records the commit,
pipeline ID, job URL, archive/member hashes, public names and definition differences.

To run the isolated cases locally with Bash, jq and Mike Farah's yq v4:

```bash
bash .circleci/test-compare-baseline.sh local /tmp/ansible-lint-pack-evidence 2.1.0
```

## Historical v2.0.0 pack jobs and continuation (#5554)

Both pack jobs run the following post-steps in order on their own
`dist/orb_source.tar.gz`. The candidate is the full `CIRCLE_SHA1` checked out
by the job.

1. `verify-packed-orb.sh` checks the final lint command in `./orb.yml`.
2. `test-compare-baseline.sh` runs the 2.0.0 suite from that checkout.
   Every case must pass, including the negative cases. A skipped case fails CI.
3. The very next run step calls `verify-packed-baseline.sh`. It verifies the
   self-test report's release, purpose, commit, job URL and script hashes,
   then calls the tested comparator on this job's archive. The identity record
   selects the published 1.1.0 source and the six differences adopted in #5552.
   The stored size and SHA-256, all four definitions, all six changes and the
   public executor, command and job name sets must match.
4. `verify-packed-install.sh` checks the packed install command and Python image.

| Purpose | Pack job and consumer | Evidence in the job's `packed-orb-structure` artifacts |
| --- | --- | --- |
| `injection` | In `lint-pack`, `orb-tools/continue` requires the setup pack. It injects that pack as `ansible-lint` into `.circleci/test-deploy.yml` and starts `test-deploy`. | `baseline-self-test-2.0.0-injection.json` and `baseline-injection.json` |
| `publication` | In `test-deploy`, the second pack builds its own archive. Production publish requires this pack and the integration jobs and runs on release tags. | `baseline-self-test-2.0.0-publication.json` and `baseline-publication.json` |

Each pack job also saves its exact `./orb.yml` member as `orb-injection.yml`
or `orb-publication.yml`. After release, download both from the tag pipeline.
Encode the Registry's decoded `orbVersion.source` string as UTF-8, preserving
its final newline exactly. Compare those bytes with each file using `cmp`,
and record the byte counts and SHA-256 hashes for #5558.

For the #5555 and #5557 handoff, match `pipeline_id` and the full `commit`
across the two pack reports. Each `job_url` identifies its own run. In each
report, `self_test.file` and `self_test.report_sha256` identify the preceding
suite result, `candidate.sha256` identifies the actual `./orb.yml`, and
`archive_sha256` identifies its tarball. A passing real comparison has
`category` equal to `adopted-differences`. The accepted changes, public
names and hashes of the baseline and adopted list are retained in the report.
The pipeline's successful `orb-tools/continue` job and the started
`test-deploy` workflow are the evidence of continuation.

The regular continuation calls `ansible-lint/execute` directly or through
its internal `python-path` command. Both use the public names
`molecule_role_test` and `molecule_playbook_test`. The wrapper declares two
boolean parameters with default `false` and forwards each to the matching
public parameter. The role and playbook jobs below show the individual flags.
The old names belong to the 1.1.0 source and examples for that release, the
migration mapping, and inputs that exercise removal or rejection of an old
key. Ticket #5555 covers the configuration-processing tests, and #5556
covers the consumer README, changelog and public examples.

## Historical v1.1.0 baseline comparison (#5538)

This section records the v1.1.0 checks and file names. For that release,
both `orb-tools/pack` jobs compared the actual packed Orb with the
published `orbss/ansible-lint@1.0.0`. The rule is section 5 of
[the contract](../docs/python-install-contract.md): in 1.1.0,
`executors.default` and `commands.execute` must not differ from 1.0.0. This
check covers the existing API only. It does not show that the new path works.

| File | Role |
| --- | --- |
| `.circleci/compare-baseline.sh` | The comparison. It checks the baseline, reads `./orb.yml` from an archive, and compares both targets. |
| `.circleci/verify-packed-baseline.sh` | Runs the comparison for the actual archive of a pack job and writes the evidence. |
| `.circleci/test-compare-baseline.sh` | Self-test. It runs the same `compare-baseline.sh` with isolated inputs. |

The post-steps of each pack job run in this order. A failed step ends the job.

1. `verify-packed-orb.sh`: the exit-code check of #5501, unchanged.
2. `test-compare-baseline.sh`: the self-test, with the tools of this job.
3. `verify-packed-baseline.sh`: the comparison of the actual archive.
4. `verify-packed-install.sh`: the install check of #5537, unchanged.

### Baseline check before every comparison

The comparison reads the identity record
`tests/baseline/orbss-ansible-lint-1.0.0.json` and the stored copy that it
names from the checkout of the candidate commit. Nothing is downloaded. Each
run first checks the size and SHA-256 of the stored copy against the expected
values of the record. Only a copy that passed is parsed.

The comparison does not run, and the step fails, when:

- the record is missing, is not JSON, lacks a required value, or names
  targets other than `executors.default` and `commands.execute`;
- the stored copy is missing, is not a regular file, or cannot be read;
- the size or SHA-256 differs from the expected value.

No script writes to `tests/baseline/`, changes an expected value, or repacks
`src/` as a substitute.

Limit: CI trusts the record of the candidate commit. If one commit changed
the stored copy and the expected values together, this check alone would not
see it. Such a change is a contract change (contract section 5.3, item 5).
To make it visible, the evidence records the SHA-256 of the record and of the
stored copy and their Git blob IDs. #5541 compares the baseline SHA-256 with
design principle 1 of `110_ロードマップ`.

### What is compared

Both sides are read by the same commands of the same `yq` and `jq` in the same
job: once as JSON (`yq -o=json`) and once as a list of every node with the tag
that `yq` resolved. The evidence records the versions of both tools, and each
step prints them first.

The pack jobs run in `circleci/circleci-cli:latest`, the default image of
orb-tools 12.5.0. Its tools are older than those of a current `cimg/base`:
in the CI run of commit `9003e4d`, its `yq` rejected the `kind` operator. The
comparison therefore uses only `path`, `tag`, `is_key`, and `...`. It was
tested locally with yq 4.30.6, 4.31.2, 4.42.1, and 4.54.3 and with jq 1.6 and
1.7.1. A local test is not the image; the versions that count are those in
the evidence of the job.

For every node of the two targets, the comparison requires the same path, the
same resolved tag, and the same scalar value. This covers the set of keys,
sequence order and length, scalar types such as boolean `false` against
string `"false"`, and every character of descriptions, defaults, enum values,
step names, environment values, the embedded script, and the default image
digest.

Ignored: mapping key order and comments. Quoting and block or flow style
disappear when YAML is parsed, so they are not compared as text.

Converting YAML to JSON loses some information. The comparison therefore also
rejects the following, which a plain JSON comparison would accept. The
baseline has none of them.

- A repeated mapping key anywhere in the packed Orb. Parsers disagree on its
  meaning. Exit status 31.
- An alias, an explicit tag, or a mapping key that is not a plain string
  inside a target. Reported as a difference, exit status 40.

Not compared: the Orb description, `display`, examples, and the new elements.
The hash of the whole Orb is not required to match.

A failed comparison prints every differing path with both values. A missing
or added subtree is reported once, at its root.

| Exit status | Category | Meaning |
| --- | --- | --- |
| 0 | `equal` | Both targets equal the baseline. |
| 20 | `baseline-record` | The identity record cannot be used. |
| 21 | `baseline-missing` | The stored copy is missing or cannot be read. |
| 22 | `baseline-mismatch` | Size or SHA-256 is not the expected value. |
| 30 | `candidate-archive` | The archive or its `./orb.yml` cannot be read. |
| 31 | `candidate-parse` | The packed Orb cannot be parsed, or repeats a mapping key. |
| 40 | `difference` | A target differs from the baseline. |
| 50 | `internal` | The check itself cannot work. |

### v1.1.0 self-test against v1.0.0

`test-compare-baseline.sh` gives every case its own temporary directory with a
copy of the identity record, a copy of the stored baseline, and an archive in
the layout of orb-tools (`./` and `./orb.yml`). It changes one of them for the
case and runs the comparison. It never changes `src/` or `tests/baseline/`
and checks at the end that the baseline files of the repository are unchanged.

A case passes only when the comparison ends with the expected exit status and
category, and reports exactly the expected differing paths. The packed Orb of
a case is the baseline with one change. Changes are made in two ways: by
replacing text in the YAML, or by changing the parsed document and writing it
as JSON. Case A02 shows that the JSON form alone is accepted.

Accepted (exit status 0, no differing path):

| Case | Target or changed input | Input for the case | Expected exit status |
| --- | --- | --- | --- |
| A01 | both | the packed Orb has the same bytes as the baseline | 0 |
| A02 | both | every mapping lists its keys in reverse order; written as JSON (flow style, quoted strings) | 0 |
| A03 | both | block-style text with only the order of mapping keys changed in both targets | 0 |
| A04 | both | comment lines and trailing comments added inside both targets | 0 |
| A05 | both | only the quoting of two string scalars changed in the block-style text | 0 |
| A06 | both | new executor and command added; Orb description, display and examples changed | 0 |

The baseline cannot be used (the comparison must not run). In B15 the packed
Orb also differs, and the result must still be 22, not 40.

| Case | Target or changed input | Input for the case | Expected exit status |
| --- | --- | --- | --- |
| B01 | record | the identity record is missing | 20 |
| B02 | record | the identity record is not JSON | 20 |
| B03 | record | the identity record has no expected SHA-256 | 20 |
| B04 | record | the identity record names only one of the two targets | 20 |
| B05 | record | the identity record points to a stored copy outside the root | 20 |
| B06 | stored copy | the stored copy is missing | 21 |
| B07 | stored copy | the stored copy is a directory, not a regular file | 21 |
| B08 | stored copy | the stored copy cannot be read (no read permission) | 21 |
| B09 | stored copy | one character of the stored copy is changed; the size is the same | 22 |
| B10 | stored copy | a newline is added at the end of the stored copy | 22 |
| B11 | stored copy | the stored copy is empty | 22 |
| B12 | record | one digit of the expected SHA-256 is changed | 22 |
| B13 | record | the expected size is changed by one byte | 22 |
| B14 | record | the record describes its stored copy with another SHA-256 than the expected one | 22 |
| B15 | stored copy | the stored copy is changed and the packed Orb differs; the hash check must end the check first | 22 |

B08 needs a user other than root. In CI a skipped case fails the self-test.

The packed Orb cannot be read as one unambiguous document (the comparison
must not run):

| Case | Target or changed input | Input for the case | Expected exit status |
| --- | --- | --- | --- |
| P01 | archive | the archive is missing | 30 |
| P02 | archive | the archive holds no ./orb.yml | 30 |
| P03 | archive | ./orb.yml is empty | 30 |
| P04 | document | ./orb.yml is not YAML | 31 |
| P05 | document | ./orb.yml holds two documents | 31 |
| P06 | document | the top level of ./orb.yml is a sequence | 31 |
| P07 | document | a mapping key is repeated; the last value equals the baseline | 31 |

A target differs (exit status 40). Cases E are `executors.default`, cases X
are `commands.execute`, and cases Y keep the JSON value but change the YAML
node.

| Case | Target | Input for the case | Expected exit status | Expected differing paths |
| --- | --- | --- | --- | --- |
| E01 | executors.default | description: one character added | 40 | `executors.default.description` |
| E02 | executors.default | docker image expression: spaces added inside << >> | 40 | `executors.default.docker[0].image` |
| E03 | executors.default | docker sequence: a second image added | 40 | `executors.default.docker[1]` |
| E04 | executors.default | default GHCR digest: one hexadecimal digit changed | 40 | `executors.default.parameters.image.default` |
| E05 | executors.default | default GHCR image: a tag in place of the digest | 40 | `executors.default.parameters.image.default` |
| E06 | executors.default | parameter type: string changed to enum | 40 | `executors.default.parameters.image.type` |
| E07 | executors.default | parameter description: block scalar \| changed to \|- (final newline removed) | 40 | `executors.default.parameters.image.description` |
| E08 | executors.default | parameter default: small changed to medium | 40 | `executors.default.parameters.resource_class.default` |
| E09 | executors.default | enum order: the first two values swapped | 40 | `executors.default.parameters.resource_class.enum[0]`<br>`executors.default.parameters.resource_class.enum[1]` |
| E10 | executors.default | enum: a value added at the end | 40 | `executors.default.parameters.resource_class.enum[4]` |
| E11 | executors.default | enum: the last value removed | 40 | `executors.default.parameters.resource_class.enum[3]` |
| E12 | executors.default | parameters: a parameter added | 40 | `executors.default.parameters.tag` |
| E13 | executors.default | parameters: a parameter removed | 40 | `executors.default.parameters.resource_class` |
| E14 | executors.default | resource_class: the parameter reference replaced by a fixed value | 40 | `executors.default.resource_class` |
| E15 | executors.default | a key added to the executor | 40 | `executors.default.environment` |
| E16 | executors.default | the executor is removed | 40 | `executors.default` |
| X01 | commands.execute | description: the final newline removed | 40 | `commands.execute.description` |
| X02 | commands.execute | parameter default: false changed to true | 40 | `commands.execute.parameters.molecule-role-test.default` |
| X03 | commands.execute | scalar type: boolean false changed to the string "false" in the text | 40 | `commands.execute.parameters.molecule-playbook-test.default` |
| X04 | commands.execute | parameter type: boolean changed to string | 40 | `commands.execute.parameters.molecule-role-test.type` |
| X05 | commands.execute | parameter description: one character removed | 40 | `commands.execute.parameters.molecule-role-test.description` |
| X06 | commands.execute | parameter name: molecule-role-test renamed to molecule_role_test | 40 | `commands.execute.parameters.molecule-role-test`<br>`commands.execute.parameters.molecule_role_test` |
| X07 | commands.execute | parameters: a parameter added | 40 | `commands.execute.parameters.config` |
| X08 | commands.execute | step order: the first two steps swapped | 40 | `commands.execute.steps[0].run.command`<br>`commands.execute.steps[0].run.name`<br>`commands.execute.steps[1].run.command`<br>`commands.execute.steps[1].run.name` |
| X09 | commands.execute | steps: the second step removed | 40 | `commands.execute.steps[1].run.command`<br>`commands.execute.steps[1].run.environment`<br>`commands.execute.steps[1].run.name`<br>`commands.execute.steps[2].run.command`<br>`commands.execute.steps[2].run.environment`<br>`commands.execute.steps[2].run.name`<br>`commands.execute.steps[3]` |
| X10 | commands.execute | steps: a step added at the end | 40 | `commands.execute.steps[4]` |
| X11 | commands.execute | step name changed | 40 | `commands.execute.steps[0].run.name` |
| X12 | commands.execute | embedded script: one character changed | 40 | `commands.execute.steps[2].run.command` |
| X13 | commands.execute | embedded script: the final newline removed | 40 | `commands.execute.steps[2].run.command` |
| X14 | commands.execute | embedded script: a space added at the end of one line | 40 | `commands.execute.steps[2].run.command` |
| X15 | commands.execute | environment value: spaces removed inside << >> | 40 | `commands.execute.steps[2].run.environment.PARAM_MOLECULE_ROLE_TEST` |
| X16 | commands.execute | environment: a variable added | 40 | `commands.execute.steps[2].run.environment.EXTRA` |
| X17 | commands.execute | final command: ansible-lint changed to ansible-lint \|\| true | 40 | `commands.execute.steps[3].run.command` |
| X18 | commands.execute | final step: the attribute when added | 40 | `commands.execute.steps[3].run.when` |
| X19 | commands.execute | first step: a run step replaced by checkout | 40 | `commands.execute.steps[0]`<br>`commands.execute.steps[0].run` |
| X20 | commands.execute | the command is removed | 40 | `commands.execute` |
| X21 | commands.execute | description: the value removed in the text, which leaves null | 40 | `commands.execute.description` |
| X22 | commands.execute | scalar type: boolean false changed to the number 0 | 40 | `commands.execute.parameters.molecule-role-test.default` |
| Y01 | executors.default | an explicit tag added to an unchanged scalar | 40 | `executors.default.parameters.image.type` |
| Y02 | executors.default | an enum value replaced by an alias of an equal value | 40 | `executors.default.parameters.resource_class.enum[0]` |
| Y03 | executors.default | an explicit tag added to an unchanged mapping key | 40 | `executors.default.description` |
| Y04 | commands.execute | boolean false written as the YAML 1.1 word no, which this parser reads as a string | 40 | `commands.execute.parameters.molecule-playbook-test.default` |

The self-test uses inputs made for the test. It shows that the comparison
detects these differences. It is not evidence about the real packed Orb;
step 3 above is.

### Evidence and gates

Both pack jobs store these files in the artifact `packed-orb-structure`, next
to the files of the other pack checks (`<purpose>` is `injection` or
`publication`):

| File | Content |
| --- | --- |
| `baseline-self-test-<purpose>.json` | Every case with its input, expected result, and actual result; tool versions; SHA-256 of the tested `compare-baseline.sh` |
| `baseline-<purpose>.json` | Commit, source tree, archive and packed-file SHA-256, baseline SHA-256 and Git blob IDs, tool versions, node counts, and a definition SHA-256 of each target on both sides; SHA-256 of the `compare-baseline.sh` that ran |

The two files of one job must name the same `comparison_sha256`. The
definition SHA-256 identifies the parsed definition of a target, not its text.

The checks are post-steps of the existing pack jobs, so the existing gates
apply without a new job or a new `requires` entry. `orb-tools/continue`
requires the setup pack, and production publish requires the continuation
pack. Tag and branch filters are unchanged. No dev publish, publishing
context, or token is added.

The final release candidate repeats the comparison (#5541). Results from
another commit are not reused.

## Historical v2.0.0 public API comparison (#5553)

The input to the comparison is the `./orb.yml` member of an Orb source archive.
The 1.1.0 identity record selects the policy adopted in #5552, journal 11411.
Both the record and its two referenced files come from the candidate checkout.
The comparison verifies the stored source's size and SHA-256 before parsing it.
The list supplies the element, path, change type and before/after states.
Each new parameter takes the full definition of the old one, including YAML
tags, child keys and description whitespace. A missing key has a different
state from a present key with a null value. Each candidate reference must
match the listed string including its spaces. Section 23 of the contract
defines the required public name sets for each pack.

Run the v2.0.0 suite from the repository root.

```sh
bash .circleci/test-compare-baseline.sh local /tmp/ansible-lint-pack-evidence 2.0.0
```

This reads the published source and builds a positive fixture by renaming
the two parameter keys and rewriting their two references. It constructs
the fixture independently of the difference list. Each case copies the
inputs to a fresh directory and invokes the same four-argument comparator
that accepts an actual archive.

```sh
bash .circleci/compare-baseline.sh . tests/baseline/orbss-ansible-lint-1.1.0.json \
  "$archive" "$result_json"
```

`$archive` names the input tar.gz and `$result_json` names the output file.
The v1.1.0 self-test is still the default when the third argument is omitted.
Both pack jobs explicitly select 2.0.0 and compare against the 1.1.0 identity record.

### Inputs and expected results

All candidate mutations below start from the six-change positive fixture.
Paths abbreviated to `P` or `E` refer to `commands.execute.parameters` or
`commands.execute.steps[2].run.environment`, respectively. In paired cases
`K` is `role` or `playbook`, and `ENV` is the corresponding
`PARAM_MOLECULE_ROLE_TEST` or `PARAM_MOLECULE_PLAYBOOK_TEST`.

| Case | Input | Expected result or mismatch path |
| --- | --- | --- |
| A01 | Apply only the two renames and the two reference updates. | Exit 0. Four definitions, six actual differences with matching before/after states and all three name sets. |
| A02 | Reorder mapping keys, use flow style, add a comment, change Orb metadata/examples and express the zero public jobs as an empty mapping. | Same result as A01. |
| B01 / B02 | Remove the baseline source / make it unreadable. B01 also has invalid candidate YAML. | Exit 21, `baseline-missing`. The message identifies the missing file or read failure. B02 requires a non-root user. |
| B03 / B04 | Append a newline / change a byte without changing the file size. B03 also has invalid candidate YAML. | Exit 22, `baseline-mismatch`. The message identifies the size or SHA-256 failure before candidate parsing. |
| L01 / L02 | Remove the list / replace one row with a duplicate. | Exit 23, `expected-differences`. |
| L03 / L04 | In the list, copy the other old definition for the new role key / give the wrong before value for a reference. | Exit 23 for a list inconsistent with the verified source. |
| L05 | Change only the expected role reference in the test copy of the list. | Exit 40 at `E.PARAM_MOLECULE_ROLE_TEST`. |
| D01 | Omit the role reference update. | `E.PARAM_MOLECULE_ROLE_TEST` |
| D02 | Also change the command description. | `commands.execute.description` |
| D03 | Swap the two new environment references. | Both `E.PARAM_MOLECULE_ROLE_TEST` and `E.PARAM_MOLECULE_PLAYBOOK_TEST` |
| W-role / W-playbook | Remove just the spaces in one reference, e.g. `<<parameters.molecule_role_test>>`. | `E.ENV` for the changed side |
| N-role / N-playbook | Leave one old key present with YAML `null`. | `P.molecule-K-test` |
| B-role / B-playbook | Set one new default to boolean `true`. | `P.molecule_K_test.default` |
| S-role / S-playbook | Set one new default to the string `"false"`. | `P.molecule_K_test.default` |
| T-role / T-playbook | Change one new parameter's description. | `P.molecule_K_test.description` |
| D04 / D05 | Add a child to the new role definition / give its default a custom YAML tag. | `P.molecule_role_test.extra` / `P.molecule_role_test.default` |
| E01 | Swap the first two resource class enum values in the default executor. | `executors.default.parameters.resource_class.enum[0]` and `[1]` |
| E02 | Change the python executor's pinned image. | `executors.python.parameters.image.default` |
| E03 | Remove the final newline from the embedded install script. | `commands.install.steps[0].run.command` |
| A-executors / A-commands | Copy a definition to a new public name in its kind. | Added name `executors.extra` / `commands.extra` |
| M-executors / M-commands | Remove the python executor / install command. | Missing name and definition `executors.python` / `commands.install` |
| R-executors / R-commands | Move that definition to `extra` in the same kind. | Both the missing and added names, plus the missing original definition |
| J01 | Add `jobs.extra` while all four definitions and six approved differences remain correct. | Added public name `jobs.extra` |
| J02 | Supply a sequence for the jobs section. | Invalid kind `jobs` |

Every candidate mismatch in the table returns exit 40. A missing or
unreadable identity record returns 20. The self-test writes
`baseline-self-test-2.0.0-<purpose>.json` to the requested evidence directory.
It checks the exact paths for each case. In the self-test results a `names.`
prefix distinguishes membership diagnostics from definition paths.

In the comparator result, `targets[].differences` compares the candidate
with the published source. `targets[].listed_differences_match` records whether
the observed paths, change types and full before/after states match the list
for that element. `targets[].mismatches` compares the candidate with the
expected result of applying the list. In each mismatch, `baseline` describes
the expected YAML node and `candidate` describes the observed node.
`public_names` reports both sets and added/missing names by kind.
`expected_differences` identifies the list by path, SHA-256 and entry count.
`policy_sha256` identifies the copy of `.circleci/baseline-policy.jq` used.
A positive result has category `adopted-differences`.
