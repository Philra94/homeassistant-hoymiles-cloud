# 1.5.0rc5 — Preserve relay automation and require live battery settings

Addresses the [HACS review](https://github.com/hacs/default/pull/10673#pullrequestreview-6537718861)
on 1.4.0 and the control paths in [#82](https://github.com/Philra94/homeassistant-hoymiles-cloud/pull/82).

- Setup and reauthentication mask the password. Re-enter it after a failed attempt.
- Switching relay automation off saves its configuration per account and station
  before the write. Switching it on restores those rules, including schedules
  and thresholds. If there is no matching backup or the disabled settings
  changed in the meantime, configure the relay in the Hoymiles app.
- A battery mode with missing, malformed or empty settings now fails before a
  write. Peak Shaving no longer invents a power limit or charge limits. Off-Grid
  can use its documented empty block when explicitly returned. The original
  device-specific write failure in [#63](https://github.com/Philra94/homeassistant-hoymiles-cloud/issues/63) still needs field confirmation.
- Fast polling resolves station time zones asynchronously. Device fetch status
  in diagnostics uses station aliases and omits device-specific cache keys.

Regression tests use simulated data. No live relay or battery writes were made.

This candidate carries the control fixes into [#87](https://github.com/Philra94/homeassistant-hoymiles-cloud/pull/87) alongside
the optional local HYT readings. The existing local configuration is retained.

Enable prereleases in HACS, choose 1.5.0rc5 and restart Home Assistant. Before
downgrading, restore any relay automation you disabled with this candidate.
Older versions cannot use the saved relay configuration.
