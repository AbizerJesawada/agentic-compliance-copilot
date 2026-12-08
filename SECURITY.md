# Security policy

## Reporting a vulnerability

Please do not open a public issue for a suspected vulnerability. Use GitHub's
private vulnerability reporting for this repository (Security → Report a
vulnerability) so the report and any reproduction details stay private.

Include the affected commit or version, the smallest reproduction you can, the
impact you believe is possible, and any relevant configuration. Do not attach
customer data, live credentials or production secrets.

## Scope and current assurance

This project is a local-first, synthetic-data pilot. Authentication, deployment
hardening and known boundaries are documented in
[security hardening](docs/security-hardening.md); readiness gates are in
[pilot readiness](docs/pilot-readiness.md).

There has been **no independent security or threat-model review**. A report is
not a promise of a bounty or a fixed response time, and the project does not
claim production readiness for sensitive customer data.

## Supported versions

The `main` branch is the supported line. Fixes are made there; older commits are
not maintained.
