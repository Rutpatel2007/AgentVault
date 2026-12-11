# Security policy

## Reporting a vulnerability

Please report security problems privately through GitHub's **Report a vulnerability** button on this repository's
Security tab (private vulnerability reporting). Do not open a public issue for a vulnerability.

Include what you found, how to reproduce it, the version or commit, and the impact you expect. We aim to acknowledge a
report within 3 business days and to share a fix plan within 14 days. We will credit you in the release notes unless
you ask us not to.

## Supported versions

| Version | Supported |
| --- | --- |
| 1.0.x (release candidates included) | Yes |
| Earlier | No |

## Scope

In scope: the gateway (`backend/app/gateway`), its admin API and Security Lab console, the Python SDK, the Docker
image and the documented deployment. Out of scope: the `twin_engine` prototype UI, denial of service by volume against a
deployment you do not own, and findings that need an already-compromised host or database administrator.

The design, trust boundaries and known limits are in [docs/threat-model.md](docs/threat-model.md) and
[docs/known-limitations.md](docs/known-limitations.md).
