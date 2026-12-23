# December 2026 baseline advisories

[Workflow run 51279259553](https://github.com/hzjanuary/ai-gateway-multi-node/actions/runs/51279259553)
identified findings in unchanged dependency and runtime inputs. The last
successful run on the base commit predated these scan results. This branch is a
targeted Amazon Linux Expat update; it does not change the security gates.

| Scope | Finding | Remediation |
| --- | --- | --- |
| Both images | Expat `2.11.0-1.amzn2023.0.1`, HIGH, CVE-2026-141596 | Keep the immutable base image digest and install signed Expat `2.11.0-1.amzn2023.0.2` from the pinned Amazon Linux `2023.12.20261218` repository. Keep the ordinary runtime parse and shared-library RPM ownership check. [AWS advisory](https://alas.aws.amazon.com/AL2023/ALAS2023-2026-3657.html) |
| UI dependency, UI image, development dependency audit | Pillow `13.0.0`, MEDIUM, CVE-2026-137940 | No fixed distribution was listed in the upstream advisory on 2026-12-23. Wait for a verified fixed release, then refresh the pinned dependency, hashes, and audit inputs. Retain failure of the advisory gate until the dependency is fixed or removed. [Pillow advisory](https://github.com/advisories/GHSA-rr9w-vmjp-9cg9) |

The headless Python requirements audit found no vulnerable packages and neither
image scan detected secrets. An update to the Expat RPM alone is not a release
approval. Keep both the UI and source advisory gates enabled and require fresh
CI image and audit evidence. No vulnerability reproduction or inference provider
traffic is required for the package update.
