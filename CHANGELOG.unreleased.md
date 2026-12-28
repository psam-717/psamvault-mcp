# Unreleased Changes

<!--
  This file tracks changes merged to main but NOT yet published to PyPI.
  It is the single place to look for "what is pending for the next release?".

  When preparing a release:
    1. Cut/paste the sections below into the GitHub release notes
    2. Prepend them to CHANGELOG.md under the new version header
    3. Clear this file's content (keep this header + comment)
    4. Bump the version, add the compatibility.json entry, then publish

  Sections: Added / Changed / Fixed / Tests / Docs. One line per user-visible change:
  `type(scope): what changed and why it matters`.
-->

## Added

- feat(browser): `browser_login` uses Chrome, then Edge, then Playwright's Chromium — the first one that starts. `PSAMVAULT_BROWSER` chooses `auto`, `chrome`, `msedge` or `chromium`
- feat(doctor): `psamvault-mcp doctor` reports which browser starts and `doctor --install-browser` downloads Playwright's Chromium with Playwright's browser cleanup disabled
- feat(compat): `compat --apply` checks for a working browser after an upgrade when browser sign-in has been used and downloads Playwright's Chromium if none starts; `--no-browser` skips it

## Fixed

- fix(browser): a browser that is installed but fails to start is reported with its own error, instead of being reported as not installed

## Tests

- test(browser): cover Chrome, Edge, Playwright's Chromium, a blocked browser, explicit choices and an unknown choice; compare the shared browser files with the CLI copy in CI
