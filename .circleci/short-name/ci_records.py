"""Read a single CircleCI run, binding artifact URLs to their actual producing job."""

import json
from pathlib import Path
import sys
from uuid import UUID

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "role-handoff"))
import verify
from verify import match, passed, select


def pipeline(project, number, revision, branch=None):
    slug = "gh/" + project
    p = verify.api(f"project/{slug}/pipeline/{number}")
    match(
        p["project_slug"] == slug and p["number"] == number and number > 0
        and str(UUID(p["id"])) == p["id"] and not p.get("errors")
        and p["vcs"]["revision"] == revision and not p["vcs"].get("tag")
        and (branch is None or p["vcs"]["branch"] == branch),
        f"{project} pipeline {number}: wrong project, revision, branch or pipeline",
    )
    return p


def workflow(p, name, selected):
    rows = verify.items(f"pipeline/{p['id']}/workflow")
    row = select(rows, "id", selected) if selected else select(rows, "name", name)
    match(
        row["name"] == name and row["project_slug"] == p["project_slug"]
        and row["pipeline_id"] == p["id"] and row["pipeline_number"] == p["number"]
        and str(UUID(row["id"])) == row["id"],
        name + ": workflow belongs to a different pipeline",
    )
    passed(row)
    return row


def successful_jobs(wf, required, *, optional=()):
    """Validate the full job list, including any named optional jobs present."""
    rows = verify.items(f"workflow/{wf['id']}/job")
    jobs = {}
    present = {row["name"] for row in rows if row["name"] in optional}
    for name in sorted(set(required) | present):
        job = select(rows, "name", name)
        passed(job)
        match(
            job["project_slug"] == wf["project_slug"] and job["type"] == "build"
            and type(job["job_number"]) is int and job["job_number"] > 0
            and str(UUID(job["id"])) == job["id"],
            name + ": invalid job identity",
        )
        jobs[name] = job
    match(len(rows) == len(jobs), wf["name"] + ": unexpected jobs in the selected workflow")
    unique_jobs(jobs.values())
    return jobs


def unique_jobs(rows):
    for key in ("job_number", "id"):
        values = [job[key] for job in rows]
        match(len(set(values)) == len(values), "duplicate job " + key)


def job_url(job):
    return f"https://circleci.com/{job['project_slug']}/{job['job_number']}"


class Artifacts:
    def __init__(self, project, job):
        self.job = job
        path = f"project/gh/{project}/{job['job_number']}/artifacts"
        self.rows = verify.items(path)
        self.paths = {row["path"] for row in self.rows}
        match(len(self.paths) == len(self.rows), job["name"] + ": duplicate artifact path")

    def read(self, path):
        row = select(self.rows, "path", path)
        # The v2 listing currently identifies the producer by its build UUID, not job number.
        expected = f"https://output.circle-artifacts.com/output/job/{self.job['id']}/artifacts/0/{path}"
        match(row["node_index"] == 0 and row["url"] == expected,
              f"{self.job['name']}: wrong artifact owner or path: {path}")
        return verify.download(expected)

    def json(self, path):
        return json.loads(self.read(path))
