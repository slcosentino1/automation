# ODD branch consolidation - 2026-12-09

The clean integration starts at `origin/main`
`f1a9c0a016a20f3e18910be9e5e066c0954f622b`.

- `feat/odd-automation-mvp` (`1f25374`) has no unique commits against this main;
  its ODD bundling, injection and refresh behavior is already integrated.
- Draft PR #1, `feat/odd-quick-fix-poc` (`25d479c`), contains eight commits on a
  divergent history. Do not merge that branch wholesale or force-push it.
- Preserve the useful runner changes: load non-empty bundled ODD through a
  focused helper; allow missing/blank optional guidance; place it after
  repository instructions and before event context. Add regressions for those
  boundaries and legacy tarball refresh, retaining existing bundling tests.
- The maintainer explicitly chose to retain main's proportional ODD text rather
  than recover the branch's longer protocol, required-workflow wording or
  mandatory task-record policy. `presets/ODD.md` remains unchanged.
- Preserve main's trusted local API-key support (`ad8048a`) and signed direct
  GitHub webhook handling (`f1a9c0a`). The divergent branch would remove auth
  configuration/tests and webhook regression tests; those reversions are
  intentionally excluded. The older branch also requires `event_type` to be a
  string before accepting forwarded envelopes; that additional restriction is
  excluded to preserve main's existing envelope compatibility. The historical
  branch remains available if that contract is revisited explicitly.
- The other historical commits cover ODD bundling, placement, tests, import
  sorting and protocol documentation; bundling/refresh are already on main,
  placement/optional loading are recovered here, and the alternate policy text
  is intentionally excluded by the maintainer's decision.

All original branches, worktrees, stashes and pre-existing local changes remain
preserved. No running service, profile, credential or installed Automation was
changed. The original draft PR should be closed as superseded only after the
clean integration merges; its branch must not be deleted by this task.

Validation: 436 prompt-guidance, preset generation/refresh, authentication and
webhook tests passed, including isolated testcontainers PostgreSQL fixtures
(7 warnings). Ruff checks/format checks and diff whitespace validation passed
for changed test modules. No live agent E2E was run. GitHub Actions reports no
runs/checks for this repository or PR despite enabled workflows; no settings
were changed. The full repository suite is not claimed.
