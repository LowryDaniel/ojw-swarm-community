# Source release checklist

Run these checks from a clean release candidate before publishing:

```bash
python3 -m pytest -q
python3 -m ruff check scripts tests
git diff --check
python3 -m scripts.community doctor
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
