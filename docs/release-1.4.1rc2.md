# 1.4.1rc2 — Login fallback and private diagnostics

Automatic login now stops at the first successful profile. A successful web
login previously triggered requests to other profiles. The explicit test
matrix still checks each selected strategy.

For [#86](https://github.com/Philra94/homeassistant-hoymiles-cloud/issues/86),
a version error can come from just one profile when the others fail for
different reasons. The integration now reports each profile's error category
and omits raw login replies. The standalone verifier also omits account and
station details, headers, response bodies and session values. Its optional
pre-inspection summary shows HTTP status and field presence.

Synthetic regressions cover the request count after success, mixed version
and credential rejections, diagnostic redaction and verifier output. The
reported account-specific rejection still needs live confirmation. The
battery action checks from [#82](https://github.com/Philra94/homeassistant-hoymiles-cloud/pull/82)
are included. The device-specific write failure in #63 remains open.

Enable prereleases in HACS, choose 1.4.1rc2 and restart Home Assistant.
