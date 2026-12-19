# 1.5.0rc3 · Local HYT battery charging state

When local HYT readings are enabled, the existing **Battery Charging** binary
sensor now follows the same fresh, signed battery power as the power and flow
direction sensors. This prevents a stale cloud charging state from contradicting
a fresh local discharge reading. Zero local power reports an unknown direction,
and a missing or expired local power reading falls back to the existing cloud
logic. The entity ID is preserved. See #87.

The regression was reproduced in a Home Assistant lifecycle test with fresh
local discharge and an older cloud charging state. The test also covers local
charging and idle, expiry and cloud fallback, and fresh local data while the
cloud coordinator is unavailable.

Install 1.5.0rc3 with HACS prereleases enabled and restart Home Assistant. The
local setup and interval are unchanged from 1.5.0rc2. Device validation for the
existing local transport was reported in #87 for the DTS-WIFI-G1 with a
HYT-12.0HV-EUG1. This patch was tested with synthetic readings. The login issue
in #86 and the device-specific battery write report in #63 remain open.
