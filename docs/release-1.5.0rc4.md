# 1.5.0rc4 — Login fixes for the local HYT candidate

This candidate carries [1.4.1rc2](https://github.com/Philra94/homeassistant-hoymiles-cloud/releases/tag/v1.4.1rc2)
into the optional HYT integration in [#87](https://github.com/Philra94/homeassistant-hoymiles-cloud/pull/87).
Automatic login stops after the first success. If login fails, the profile
summary shows normalized reasons and omits the raw reply. The standalone
login check reports status and counts without account or session details.

For [#86](https://github.com/Philra94/homeassistant-hoymiles-cloud/issues/86),
mixed failures were reproduced with synthetic replies. A version rejection on
one profile can determine the setup error even when other profiles return a
different reason. Live validation with the affected account is pending.

The local measurements and charging state fix from RC3 are included.
Enable prereleases in HACS, choose 1.5.0rc4 and restart Home Assistant.
