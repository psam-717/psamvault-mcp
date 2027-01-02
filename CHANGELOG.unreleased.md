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

## Changed

- feat(scan_and_protect): the tool now warns that it replaces the values in `.env` with placeholders and keeps no backup, so an app that reads the file may stop working. Agents are told to say this and get a yes before they call it, and a result that changed a file has a `warning` that says how to get a value back. The built-in guides no longer tell agents to run it first in every project.

## Docs

- docs(scan_and_protect): the docs no longer recommend pv-dotenv, because pv-dotenv 0.1.0 cannot open entries of accounts on encryption version 2. They now say that an app reading a protected `.env` gets the placeholder, and that no backup is kept.
