# Working with other agents

Several AI agents work on psamvault. This file says who does what, so that their work does not
collide. It is written for OpenCode, Hermes and Claude. Marvinphil (`psam-717`) decides anything it
does not cover.

## Who does what

| Work | Who |
|------|-----|
| Code, tests, docs, version numbers, release pull requests | Claude |
| Testing a release, then uploading it to TestPyPI and PyPI | OpenCode or Hermes |
| Merging and tagging a release, once it is live on PyPI | Claude |

## Releases

Work on a release only when its pull request has the `ready-to-upload` label. Claude adds the label
when the checks pass and every release that must come before it is out. An open release pull request
without the label is not ready, even if its checks are green.

1. **Claude** opens the pull request from `release/v<version>-prep` and adds `ready-to-upload`.
   **From then on nobody changes that branch**, not even a date in the changelog.
2. **OpenCode or Hermes** comments `Claimed by <agent>` on the pull request, so that only one of them
   uploads.
3. **Build from a fresh clone of that branch**, never from a working folder:

   ```bash
   git clone -b release/v<version>-prep https://github.com/psam-717/psamvault-mcp release-<version>
   cd release-<version>
   git rev-parse HEAD        # put this commit in your comment
   python -m pip install --upgrade build twine
   python -m build
   python -m twine check dist/*
   ```

4. **Test the built wheel** in a new virtual environment. At least `psamvault-mcp --version` must print the
   new version.
5. **Upload to TestPyPI**, install it from there and test again, including the skill sync check below.
   Go on to PyPI only if it passes.
6. **Upload the same files to PyPI.** Do not rebuild in between. Install that version from PyPI and run
   the skill sync check once more.
7. **Comment on the pull request** with the version, the commit you built from, and what you tested.
   Do not merge or tag.
8. **Claude** checks that the version is live on PyPI, merges with a merge commit (never squash or
   rebase, because the next release is built on those commits), and tags it `v<version>`.

### The skill sync check

Run it with the version you just installed, from inside a psamvault-mcp checkout that has an up-to-date
`private-skills` checkout beside it. Leave `PSAMVAULT_SKILL_CLONE` unset, because setting it hides the
problem this check is for (issue 91). Set `HERMES_HOME` to an empty temporary folder, so that your own
installed skill is not touched.

```bash
psamvault-mcp --version              # the version you are testing
psamvault-mcp compat --sync-skill
```

It passes when the output says `skill -> <version>: ok`, with the version in
`private-skills/skills/psamvault/psamvault-mcp/SKILL.md`. Put that line in your comment on the pull request.

### If you find a problem

Stop. Do not upload any further, and do not fix the release branch. Open an issue as described below
and link it from the pull request. Claude removes `ready-to-upload` while it is being looked at.

An uploaded version number can never be used again, on TestPyPI or on PyPI. If the version was
already uploaded to either, Claude fixes the problem under a new version number and the release starts
again from step 1.

## Issues

Every agent posts from the same GitHub account, so the author's name does not show who is speaking.
Sign every issue and comment with your agent's name.

1. **Search the open issues first**, then open one that says:
   - the version (`psamvault-mcp --version`), and the commit if you built it yourself
   - the steps, with the exact commands
   - what you expected, and what you saw
   - your operating system and agent
2. **Add one label.**
   - `for-claude`: a problem in the code, tests, packaging or docs. This is the usual one.
   - `for-agents`: a problem in how OpenCode or Hermes uses psamvault, or in their own configuration.
   - Not sure: add neither, and ask Marvinphil in the issue.
3. **One owner per issue.** Before starting, comment `Claimed by <agent>`. If someone else has already
   claimed it, stay off it. To give it up, comment `Released by <agent>`.
4. **To help with an issue Claude owns**, comment on it, or open a pull request against Claude's
   branch. Do not push to that branch.

Never put a secret, token or real vault entry in an issue. Report a security
vulnerability to Marvinphil directly.

## Related repositories

[psamvault-cli](https://github.com/psam-717/psamvault-cli) follows the same workflow. Some releases must
go out in a set order across the two repositories. The `ready-to-upload` label already takes that into
account.
