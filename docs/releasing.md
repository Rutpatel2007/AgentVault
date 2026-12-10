# Releasing

Releases are built by `.github/workflows/release.yml` when a version tag is pushed. Nothing is published from a
developer's machine.

## Cut a release

1. Set the version in `backend/app/gateway/__init__.py` (`GATEWAY_VERSION = "1.0.0"`) and in
   `sdk/python/pyproject.toml` (PEP 440 form: `1.0.0`, or `1.1.0rc1` for `1.1.0-rc1`).
2. Move the `Unreleased` section of `CHANGELOG.md` under the new version and date.
3. Merge to `main`, then tag the merge commit:

   ```bash
   git tag -a v1.0.0 -m "1.0.0" && git push origin v1.0.0
   ```

The workflow then:
1. runs the full CI on the tagged commit (tests, lint, types, dependency audit, acceptance and restore rehearsal);
2. stops if the tag, the gateway version and the SDK version disagree;
3. builds `ghcr.io/<owner>/agentvault:<version>` for linux/amd64 and linux/arm64, with an SBOM and build provenance,
   and pushes it. `latest` moves only for versions without a pre-release suffix;
4. builds the SDK wheel and source package and checks their metadata;
5. creates the GitHub Release with the SDK files attached (marked as a pre-release for `-rc` tags);
6. publishes the SDK to PyPI, only if set up (below).

## Verify an image

```bash
gh attestation verify oci://ghcr.io/<owner>/agentvault:1.0.0 -R <owner>/AgentVault
docker buildx imagetools inspect ghcr.io/<owner>/agentvault:1.0.0 --format '{{ json .SBOM }}'
```

Deploy by digest (`ghcr.io/<owner>/agentvault@sha256:...`) in production so the image cannot change under you. In
`docker-compose.yml`, set `image:` on the `migrate` and `gateway` services and remove `build:` from `migrate`.

## One-time setup

- **Container registry:** nothing to set up. After the first release, open the package's settings on GitHub
  (Packages, agentvault) and set its visibility to public if others should pull it without logging in.
- **PyPI (optional):**
  1. Create the project `dow-sdk` on PyPI and add a trusted publisher: this repository, workflow `release.yml`,
     environment `pypi`.
  2. In the repository settings, create the environment `pypi`, and add the Actions variable `PYPI_PUBLISH=true`.
  No PyPI token is stored anywhere.
