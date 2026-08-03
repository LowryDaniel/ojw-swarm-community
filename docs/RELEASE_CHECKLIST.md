# Source release checklist

Run these checks from a clean release candidate before publishing:

```bash
python3 -m pytest -q
python3 -m ruff check .
git diff --check
python3 -m scripts.community doctor --human
python3 -m scripts.community mode status
python3 -m scripts.community compare status
```

Also verify that no tracked file contains a credential, private handoff,
runtime state, absolute local path, or generated model response. Run a secret
scanner against both the candidate diff and complete Git history. Confirm that
the README's documented links and commands exist in a fresh clone.

Publication remains a human decision. Do not change repository visibility or
push a release as part of this checklist. Before publishing, set the README
clone command and the optional package repository/issue URLs to the newly
created release repository; never point them at the private-history source.

## GitHub release after a reviewed merge

Create the first tag only after the release PR is reviewed, CI is green, and
the commit has merged to `main`. Do not tag an unmerged branch.

```bash
git checkout main
git pull --ff-only origin main
git tag -a v0.1.0 -m "OJW Swarm community 0.1.0"
git push origin v0.1.0
gh release create v0.1.0 --title "OJW Swarm community 0.1.0" --generate-notes
```

Before the GitHub release, confirm the tag points to the reviewed `main`
commit, the generated notes do not reveal local paths or credentials, and the
quick-start commands work in a fresh clone.
