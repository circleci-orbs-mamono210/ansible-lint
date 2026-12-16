## 3.0.0 prototype and migration inputs

This is the isolated input for Redmine #5620. Use the saved
`orb_source.tar.gz` for the comparison tests in #5621 and the preliminary
configuration tests in #5624. Read the file sizes and SHA-256 values in
[build.json](build.json) before use. The archive must contain exactly one
regular `./orb.yml`. Never derive an input from the expected differences.

Only `src/commands/execute.yml` and `src/scripts/install-molecule-test-roles.sh`
changed in the detached checkout. The Orb description and examples in this
fixture still refer to 2.1.0 behavior. #5624 changes those separately and
repeats the tests with the actual candidate. The fixture is outside the
[contract and baseline](../../../docs/python-install-contract.md#254-comparing-the-two-packs-for-300)
and supplies no release evidence.

### Reproduce the fixture

Run the following with Bash from the Orb repository root, using the versions
in the build record. `pack.py` is a local fixture generator for this source
layout. It uses Python and PyYAML, without the CircleCI CLI. It reads only
the specified source tree. It preserves script newlines and escapes literal
`<<` in included scripts as required by the existing install check. The
unmodified control matches the saved Registry YAML byte for byte. The
Registry copy itself comes from the #5593 publication record.

```bash
set -euo pipefail
fixture="$PWD/tests/fixtures/v3-prototype"
base=111101f9cf9b8df0dc9c4e556a68abac115d4839
tmp=$(mktemp -d)
git worktree add --detach "$tmp/orb" "$base"
python3 "$fixture/pack.py" "$tmp/orb/src" "$tmp/control.tar.gz"
tar -xOzf "$tmp/control.tar.gz" ./orb.yml | cmp - tests/baseline/orbss-ansible-lint-2.1.0.yml
git -C "$tmp/orb" apply --check "$fixture/src.patch"
git -C "$tmp/orb" apply "$fixture/src.patch"
python3 "$fixture/pack.py" "$tmp/orb/src" "$tmp/rebuilt.tar.gz"
cmp "$tmp/rebuilt.tar.gz" "$fixture/orb_source.tar.gz"
git -C "$tmp/orb" apply --reverse "$fixture/src.patch"
git worktree remove "$tmp/orb"
```

The original patch was captured with
`git -c diff.suppressBlankEmpty=true diff --full-index --binary --src-prefix=a/ --dst-prefix=b/ -- src/`
at the base revision in the detached checkout. The local archive uses USTAR
and gzip with zero timestamps. Compressor versions can affect archive bytes.
Always use the recorded archive for the preliminary tests.

### Migration assignments

The rows follow project 319, `300_ロードマップ` v1. All calls in 3.0.0 use
`execute` without arguments. Test both `default` and `python` with `install`
on the latter. These are planned inputs and expectations, not results.

- **Orb** means `circleci-orbs-mamono210/ansible-lint`. Fixture paths below
  start at `tests/fixtures/`. #5622 prepares the runtime checks for #5627.
  #5624 checks both valid calls and 12 invalid calls at configuration time.
- **Consumer** means `ansible-roles-mamono210/epel`. #5623 prepares the ZIP
  for #5628. Record the actual test revision separately from the reference
  revision below. The four control runs and two placement runs share one
  candidate and consumer revision.

| Row | 2.1.0 input or purpose | Migration to 3.0.0 | Repository and test input |
| --- | --- | --- | --- |
| 1 | Neither key, external role | Update the Orb version if the dependency is declared and standard conditions hold. | Orb #5627, `omitted/external`. Lint fetches the declared revision and resolves the playbook reference. |
| 2 | Neither key, namespaced self role | Update the Orb version if metadata and the reference agree. | Orb #5627, `omitted/self`. Resolve `mamono210.omitted_self` to the checkout with zero self installations. Consumer #5628 B checks the author fallback. |
| 3 | Either or both keys set to `false` | Delete every explicit key. For a remaining purpose previously enabled by `true`, apply rows 4–6 as appropriate. | Orb #5624, reject each key with both booleans, all four pairs and both old hyphenated keys with both booleans. Accept omission on both paths. |
| 4 | `molecule_role_test: true` for a short name | Remove the key in the same change that qualifies the scenario name. Check metadata first. | Consumer #5628, A and B with no self installation. Require only missing `epel` and exit 2 for A, checkout resolution and exit 0 for B. |
| 5 | Separate need to place the self role before lint | Use a consumer step after tool preparation. Keep the namespaced reference. | Consumer #5628, two separate B jobs. Verify the placement source and revision against the consumer's `CIRCLE_REPOSITORY_URL` and `CIRCLE_SHA1`, then verify resolution to the checkout and exit 0. |
| 6 | `molecule_playbook_test: true` | Delete the key. Use lint resolution when sufficient, or run `ansible-galaxy install -r roles/requirements.yml` in a consumer step before `execute`. | Orb #5627, `omitted/external` in separate clean runs with and without consumer pre-installation. Check which actor fetched the pinned revision and when. |
| 7 | Both keys set to `true` | Delete both, qualify the self reference and decide separately on external pre-installation. The consumer orders any separate steps. | Orb #5624 rejects the pair. Combine Consumer #5628 B and the separate placements with Orb #5627 row 6. Orb `playbook/` also checks coexistence of distinct external and scenario dependencies. |

In row 7 these are complementary tests. The `playbook/` input distinguishes
`fixture_playbook_epel` from `fixture_molecule_epel`. It does not model a
self role. #5627 also covers `omitted/scenario`, `omitted/none` and separate
normal and violation inputs. A one-time Molecule check in #5629 is outside
the release conditions.

### Historical example and fixed input

The reference is
[epel at f8a2fbeb5843df6532f6d9eed2c45b2c94854c3d](https://github.com/ansible-roles-mamono210/epel/tree/f8a2fbeb5843df6532f6d9eed2c45b2c94854c3d).
The regular workflow in `.circleci/config.yml` lines 701, 828–836 and
914–936 uses `@0.0.3` and `molecule-role-test: true`. The separate
`5587` verification workflow at lines 5–9, 740–827 and 904–913 uses
the inline 2.1.0 candidate with omission or `molecule_role_test: true`.
The embedded YAML matches the 2.1.0 Registry source. These observations
cover the fixed configuration only and establish no production usage.

At this revision, `meta/main.yml` lines 3–10 give `author: mamono210`
and `role_name: epel`. Change only line 8 of
`molecule/default/converge.yml`. Verify the actual checkout and hash each
input again at test time.

| Input | Entry | Bytes | SHA-256 |
| --- | --- | ---: | --- |
| A | `- epel` | 103 | `ea37a6e9b3793d65cdf242f665f4a139abf13407e33b3639652c62e163ea7474` |
| B | `- mamono210.epel` | 113 | `dc5231791e2ff9aeb1c0d1caf0f3842f2c2b34f1af2471af83f0cd503363dfd4` |
