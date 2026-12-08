# Amazon Linux 2023 container release candidate

This is a container remediation candidate, not a publication receipt or
production approval. The existing v0.1.0 source-only pre-release and its
historical failed Debian image scans are unchanged. The installed base is the
vendor's Amazon Linux 2023 minimal release 2023.12.20261204.0 for linux/amd64,
with a digest-pinned manifest, AWS package and repository signing, a retained
RPM database, and the exact CPython 3.13.18 RPM and libraries from
[ALAS2023-2026-3561](https://alas.aws.amazon.com/AL2023/ALAS2023-2026-3561.html).
Both variants use binary-only lock hashes and the same non-root runtime.
OpenTelemetry API 1.45.2 remedies
[GHSA-mf5v-w3w3-f6cg](https://github.com/open-telemetry/opentelemetry-python/security/advisories/GHSA-mf5v-w3w3-f6cg).

## Owner decision and release limitations

On 2026-12-08, the repository owner authorized publication of both image
variants after verification and chose the MIT option for the `whereami`
component bundled in the hash-locked PyArrow 26.0.0 wheel. The upstream
[Apache Arrow license](https://raw.githubusercontent.com/apache/arrow/apache-arrow-26.0.0/LICENSE.txt)
expressly offers MIT OR WTFPLv2 for that component. This choice does not
replace PyArrow's overall Apache-2.0 license. Keep the original complete LICENSE
and NOTICE and the raw Trivy WTFPL match unchanged. The license-category
classification is not a vulnerability result or a scanner waiver.

AWS still lists two Medium Expat vulnerabilities as awaiting fixes:
[CVE-2026-77214](https://explore.alas.aws.amazon.com/CVE-2026-77214.html)
and [CVE-2026-102633](https://explore.alas.aws.amazon.com/CVE-2026-102633.html).
They were absent from the native local experimental scan, not resolved. Advise
users of these pending vendor patches. Continue checking AWS advisories and
refresh this pinned release when a signed fix is available. A scan with no
HIGH/CRITICAL vulnerability rows is not a claim of no known vulnerabilities.
Live-provider acceptance stays blocked; no SLA or production readiness claim.

## Required verification and distribution

1. Record the exact clean source archive SHA, OCI image configuration and
   manifest digests, distribution inventories, signed RPM versions, scanner
   and DB identity, all raw findings, and SBOMs. Assess source quality,
   vulnerability/secret gates, and redistribution obligations independently;
   failed checks stay failed.
2. Require both hosted Python source jobs, both Docker/Compose runtime jobs,
   and both full security gates to pass on the exact intended source SHA.
   Check genuine branch push and PR runs, including the existing protected
   `source` context. It fails unless both complete matrices succeed. Follow repository rules and required
   reviewer decisions, then verify the exact main SHA and release artifacts
   again after a normal merge. From the verified main SHA, a manual verify
   run with `retain_verified_images` can preserve tested archives for three
   days. This action does not publish anything. Verify each archive SHA-256
   against its security summary before transferring it.
3. Inspect package visibility/access, signing or attestation requirements and
   existing tags. Proposed namespace: `ghcr.io/hzjanuary/ai-gateway-multi-node`,
   with separate versioned headless and UI tags. Do not re-use or retarget an
   existing tag, add an unverified multi-platform claim, or publish a floating
   tag. Link the package to its source repository and use the final pulled
   amd64 digest to identify each published image. OCI manifest digests may
   change across archive/registry representations; reverify any differing
   final content instead of transferring approval by tag.
4. Record the owner's separate license decision alongside the full notices and
   raw finding. Review OS package licenses and applicable redistribution
   obligations before public distribution. Publish the exact verified
   artifacts and their final digests with these limitations only after all
   checks are satisfied. No inference or deployment is in scope.
