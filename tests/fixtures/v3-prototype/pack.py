"""Rebuild only the #5620 test fixture from a detached src tree. No CI use."""

import gzip
import io
from pathlib import Path
import re
import sys
import tarfile

import yaml


class LiteralDumper(yaml.SafeDumper):
    def increase_indent(self, flow=False, indentless=False):
        return super().increase_indent(flow, False)


def string(dumper, value):
    style = "|" if "\n" in value else '"' if value == "2.1" else None
    return dumper.represent_scalar("tag:yaml.org,2002:str", value, style=style)


LiteralDumper.add_representer(str, string)


def read(path):
    return yaml.safe_load(path.read_bytes())


def layout(text):
    # The Orb uses four-space levels and a compact "- run:" sequence.
    inside_run = False
    for line in text.splitlines():
        if line and not line.startswith(" " * 20):
            inside_run = False
        if line.startswith((" " * 12 + "-   run:", " " * 12 + "-   image:")):
            inside_run = line.endswith("run:")
            line = line.replace("-   ", "- ", 1)
        elif inside_run and line:
            line = line[4:]
        yield line


def build(src):
    # The fixed source uses only top-level commands, executors and examples.
    orb = read(src / "@orb.yml")
    for kind in ("commands", "executors", "examples"):
        orb[kind] = {}
        for path in sorted((src / kind).glob("*.yml")):
            item = read(path)
            if kind == "examples":
                usage = item["usage"]
                usage["version"] = str(usage["version"])
            else:
                # Keep the definition maps in stable order.
                item = yaml.safe_load(yaml.safe_dump(item, sort_keys=True))
            orb[kind][path.stem] = item
    for command in orb["commands"].values():
        for step in command["steps"]:
            run = step["run"]
            include = re.fullmatch(r"<<include\((scripts/[a-z-]+\.sh)\)>>", run["command"])
            if include:
                script = (src / include[1]).read_bytes().decode("utf-8")
                run["command"] = script.replace("<<", r"\<<")
            elif "<<include(" in run["command"]:
                raise ValueError("unhandled script include")
    text = yaml.dump(orb, Dumper=LiteralDumper, sort_keys=False, indent=4, width=100000)
    text = "\n".join(layout(text)) + "\n\n"
    if yaml.safe_load(text) != orb:
        raise ValueError("YAML round trip changed a value")
    return text.encode("utf-8")


def archive(data):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        root = tarfile.TarInfo("./")
        root.type = tarfile.DIRTYPE
        root.mode = 0o755
        tar.addfile(root)
        member = tarfile.TarInfo("./orb.yml")
        member.size = len(data)
        tar.addfile(member, io.BytesIO(data))
    return gzip.compress(stream.getvalue(), compresslevel=9, mtime=0)


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("Usage: pack.py SRC NEW_ARCHIVE")
    packed = archive(build(Path(sys.argv[1])))
    with Path(sys.argv[2]).open("xb") as dest:
        dest.write(packed)
