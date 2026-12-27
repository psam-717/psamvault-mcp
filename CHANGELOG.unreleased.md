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

- `feat(presence): each server keeps a small file in ~/.psamvault/agents with the name its agent gave, versions, start and last check-in times, and whether the vault can be opened, so the psamvault dashboard can list the connected agents`. The file never has a secret or an entry name, and files older than 30 days are deleted.

## Tests

- `test(presence): the file over a real stdio session, a closed connection, an expired login and a locked keyring`.
