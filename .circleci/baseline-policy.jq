# Compile each release's adopted list against its verified, published baseline.
# Paths in the list are data. No expression from the list is executed.
def parts:
  if type == "string" and
     test("^[A-Za-z_][A-Za-z0-9_-]*(\\[[0-9]+\\])*(\\.[A-Za-z_][A-Za-z0-9_-]*(\\[[0-9]+\\])*)*$")
  then [scan("[A-Za-z_][A-Za-z0-9_-]*|[0-9]+") |
        if test("^[0-9]+$") then tonumber else . end]
  else error("invalid policy path: \(.)") end;

def state($doc; $path):
  ($doc | getpath($path[:-1])) as $parent
  | if ($parent | type) != "object" then error("expected a mapping at \($path[:-1])")
    elif ($parent | has($path[-1])) then {present:true, value:$parent[$path[-1]]}
    else {present:false} end;

def compile_entry($base; $targets):
  . as $e
  | ($e.element | parts) as $element
  | ($element + ($e.path | parts)) as $p
  | if ($targets | index($e.element)) == null or $e.release_type != "major"
       or ($e.reason | type) != "string" or ($e.reason | length) == 0
       or state($base; $p) != $e.before
    then error("invalid element, release, reason or before value at \($p)") else . end
  | . + {parts:$p}
  | if .change == "missing" and .before.present and .after == {present:false} then .
    elif .change == "added" and .before == {present:false} then
      ($element + (.copy_from_baseline | parts)) as $src
      | state($base; $src) as $source
      | if $source.present and ($source.value | type) == "object" and $source == .after
        then . + {copy_parts:$src}
        else error("new definition differs from its baseline source at \($p)") end
    elif .change == "changed" and (.before.value | type) == "string" and
         (.after.value | type) == "string" and .after == {present:true, value:.after.value}
         and .before != .after then .
    else error("invalid presence, value or change type at \($p)") end;

def changes_for_200($base; $r):
  $list[0] as $l
| if ($list | length) != 1 or $l.baseline != ($r.orb + "@" + $r.version)
     or $l.target != ($r.orb + "@2.0.0") or $l.baseline_source != $r.stored_copy.path
     or ($l.differences | type) != "array"
  then error("expected one difference list for this baseline and 2.0.0") else . end
| [$l.differences[] | compile_entry($base; $r.ci_reference.comparison_targets)] as $rows
| if ($rows | map(.change) | sort) != ["added","added","changed","changed","missing","missing"]
     or ($rows | unique_by(.parts) | length) != 6
  then error("expected six distinct paths: two removals, two additions and two references")
  else . end
| if ($rows | map(select(.change == "missing").parts) | sort) !=
     ($rows | map(select(.change == "added").copy_parts) | sort)
  then error("each new definition must copy one removed definition") else $rows end;

def changes_for_300($base; $r):
  $list[0] as $l
| if $r.record_version != 1 or $r.ticket != 5620 or $r.target_release != "3.0.0" or
     $r.stored_copy.path != "tests/baseline/orbss-ansible-lint-2.1.0.yml" or
     $r.ci_reference.expected_differences != "tests/baseline/expected-differences-2.1.0-to-3.0.0.json" or
     $r.ci_reference.public_names != {executors:["default","python"], commands:["execute","install"], jobs:[]} or
     ($list | length) != 1 or $l.record_version != 1 or $l.ticket != $r.ticket or
     $l.baseline != ($r.orb + "@" + $r.version) or $l.target != ($r.orb + "@" + $r.target_release) or
     $l.baseline_source != $r.stored_copy.path or ($l.differences | type) != "array"
  then error("expected the identity and list adopted in #5620 for 2.1.0 to 3.0.0") else . end
# A removed mapping is one difference with its entire old value. The list
# supplies the new strings, including every byte of the scenario script.
| if ($l.differences | map([.path, .change]) | sort) !=
     [["parameters","missing"], ["steps[2].run.command","changed"],
      ["steps[2].run.environment","missing"], ["steps[2].run.name","changed"]]
  then error("expected exactly the four adopted execute paths and operations")
  else [$l.differences[] | compile_entry($base; ["commands.execute"])] end;

. as $base | $record[0] as $r
| (if $r.version == "1.1.0" then
     {target_release:"2.0.0", entries:changes_for_200($base; $r)}
   elif $r.version == "2.0.0" then
     # #5584 binds the otherwise indistinguishable [] to this version pair and path.
     if $r.target_release != "2.1.0" or
        $r.stored_copy.path != "tests/baseline/orbss-ansible-lint-2.0.0.yml" or
        $r.ci_reference.expected_differences != "tests/baseline/expected-differences-2.0.0-to-2.1.0.json"
     then error("expected the source and list adopted for 2.0.0 to 2.1.0")
     elif $list != [[]] then error("expected exactly one empty JSON array")
     else {target_release:$r.target_release, entries:[]} end
   elif $r.version == "2.1.0" then
     {target_release:"3.0.0", entries:changes_for_300($base; $r)}
   else error("unsupported baseline for an adopted difference list") end) as $policy
| (reduce ["executors","commands","jobs"][] as $k ({};
     .[$k] = (if ($base | has($k)) then ($base[$k] | keys) else [] end))) as $names
| [$names | to_entries[] | .key as $kind | .value[] | $kind + "." + .] as $targets
| if $names != $r.ci_reference.public_names or ($targets | sort) != ($r.ci_reference.comparison_targets | sort)
  then error("identity record disagrees with baseline public names")
  else $policy + {public_names:$names} end
