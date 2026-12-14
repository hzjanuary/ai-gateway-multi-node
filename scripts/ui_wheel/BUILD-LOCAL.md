# Build the Gateway UI wheel from verified source

Gateway's optional admin/chat UI is built from Streamlit 1.66.1 with the unused browser Graphviz renderer omitted. The headless Docker target contains neither Streamlit nor its frontend assets. The UI accepts only the downstream wheel and does not fall back to the upstream PyPI package.

## Inputs and ordinary CI

- **inputs.json** locks the upstream commit, source archive, overlay patches, executable digests, build tools and wheel. **official-sources.json** specifies the exact public input URLs, sizes and SHA-256 hashes. GitHub's currently served gzip archive and the original gzip have different compression; their decoded tar is byte-identical. CI checks both the current compressed download and the bounded decoded tar. Do not update either pin to accept an unexplained upstream response.
- The standard GitHub workflow invokes **scripts/ui_wheel/prepare_ci.py** independently on every source and image job before the locked Python sync. It fetches public inputs into initially empty scratch and seeds the exact immutable dependency lock from public npm with Yarn lifecycle scripts disabled.
- The subsequent compilation uses the verified inputs offline, in a separate loopback-only namespace as the unprivileged runner. If the runner cannot create a namespace and drop privileges, the build fails; do not remove that boundary. The verifier checks exact wheel SHA, ZIP/RECORD, file modes, complete frontend graph, static omission, and licenses/notices before staging a copy in **vendor/gateway-ui/**. No raw source archive, wheel or image archive is uploaded by CI.

## Local offline build and use

Acquire the pinned public inputs and seed the checked cache in isolated private scratch. See **python3 scripts/ui_wheel/build.py --help**: pass the verified source archive, offline native/Python input directory, exact tool paths, checked cache, and a new private work directory. Run the compile phase in a loopback-only namespace or equivalent offline worker. Do not substitute versions, use loose package sources or edit compiled assets.

The admitted wheel is **streamlit-1.66.1+gateway.local1-py3-none-any.whl**, 9,865,454 bytes, SHA-256 **a99ef5f8dcb1e738ad37d88a7f6b68ca39e656915ccd25073c2ed8b91bb3b16a**. Check it with **python3 scripts/ui_wheel/verify.py** and the actual pinned wheel path; add the **--stage-dir vendor/gateway-ui** option to stage it into a new directory. Do not commit the wheel. Change admission pins only after reviewing the source or tool change and independently reproducing the new output.

Build the optional UI target **runtime-ui** only with the verified staged wheel. Its pip installation uses no index and requires the exact hash. The default headless Docker build does not need or consume this wheel. Local **uv 0.6.5** source sync validates optional local paths even when the extra is not selected; without the wheel, use the headless Docker target or the independent **requirements.txt**. Clean-archive smoke hashes the pristine archive first; the full-quality headless lane stages the verified wheel in a separate quality copy, not in the headless image context.

## What this establishes

Independent local source builds, including the portable official Node/Astral tools, produced the same wheel bytes. A fresh public npm seed reproduced all 1,427 cached archives byte-for-byte. The verifier covers 876 RECORD members, 339 linked Vite nodes, 301 JS/WASM assets and exact notices. These are measured build and input checks, not a blanket CVE, license or whole-image reproducibility claim. The upstream Streamlit advisory baseline remains audited alongside actual installed packages, image and asset checks.

Two candidate AL2023 images passed isolated local Podman service tests. If the repository workflow runs on hosted CI, **release_smoke.py** starts the two exact Docker image variants separately and checks all profiles using **docker compose config**. It does not run **docker compose up** or render the UI in Chromium. See [the independent native verification plan](../../docs/validation/gateway-native-containers.md) for those outstanding checks. The presence of a workflow is not evidence that it passed.

Do not use the earlier retained UI image, obsolete archive signature binding, or a stock Streamlit wheel as evidence for this candidate. Current vendor advisories, complete source and notice review, exact hosted verification and approved retention/signing remain separate release prerequisites for both images.
