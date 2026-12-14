# 🏷️ Releasing Route Me There

A release is a version tag on `main`. Pushing the tag starts the **Release** workflow
([`.github/workflows/release.yml`](.github/workflows/release.yml)), which tests the tagged commit, publishes the
multi-arch image to Docker Hub as [`ejo2001/route-me-there`](https://hub.docker.com/r/ejo2001/route-me-there) and
creates the GitHub Release. Versions follow SemVer, with no breaking changes within 1.x
([policy](docs/DEVELOPMENT.md#9-versioning-and-releases)).

## Contents

1. [Cutting a release](#1-cutting-a-release)
2. [What the workflow does](#2-what-the-workflow-does)
3. [Release candidates](#3-release-candidates)
4. [When something goes wrong](#4-when-something-goes-wrong)
5. [One-time setup](#5-one-time-setup)

---

## 1. Cutting a release

1. **Bump the version on a branch.** `backend/pyproject.toml` is the single source; the script also updates
   `backend/uv.lock`, `frontend/package.json` and `frontend/package-lock.json`:

   ```bash
   git switch main && git pull --ff-only
   git switch -c release/v1.2.0
   python3 scripts/bump_version.py 1.2.0
   ```

2. **Update [CHANGELOG.md](CHANGELOG.md).** Rename `## [Unreleased]` to `## [1.2.0] - YYYY-MM-DD` (today's date),
   start a new empty `## [Unreleased]` above it, and update the compare links at the bottom:

   ```markdown
   [Unreleased]: https://github.com/Ejo2001/route-me-there/compare/v1.2.0...HEAD
   [1.2.0]: https://github.com/Ejo2001/route-me-there/compare/v1.1.0...v1.2.0
   ```

   The workflow refuses a tag without its section, because that section becomes the release notes. Check it with
   `python3 scripts/changelog_section.py 1.2.0`.

3. **Run the checks** ([DEVELOPMENT.md §6.3](docs/DEVELOPMENT.md#63-the-full-check-before-a-pull-request)), commit
   (`chore(release): 1.2.0`), open a pull request, wait for CI to pass and merge it.

4. **Tag the merge commit on `main` and push the tag:**

   ```bash
   git switch main && git pull --ff-only
   python3 scripts/bump_version.py --check      # prints 1.2.0
   git tag -a v1.2.0 -m "Route Me There v1.2.0"
   git push origin v1.2.0
   ```

5. **Watch the run** under *Actions → Release*. When it is done, check the GitHub Release, the tags on Docker Hub
   and the run summary, which has the digest of the multi-arch image and of each architecture.

6. **If `deploy/DOCKERHUB.md` changed, update the Docker Hub overview by hand.** Open *Docker Hub → Repositories →
   route-me-there → Overview → Edit* and paste the file. The workflow cannot do this: Docker Hub's API only accepts
   repository description updates from a token with *Read, Write, Delete* scope, and the release token is kept at
   *Read & Write*.

Never move or re-use a published tag. To fix a release, publish a new patch version.

## 2. What the workflow does

It runs only for pushed tags matching `v*.*.*`, never for pull requests. It uses no third-party actions: plain `git`,
the runner's `docker buildx` and `gh`, and images pinned by digest.

Each architecture builds on a runner of its own kind: `linux/amd64` on `ubuntu-24.04`, `linux/arm64` on GitHub's
`ubuntu-24.04-arm` (free for public repositories). Nothing is emulated: the v1.1.0 run built arm64 under QEMU and
ran past its two-hour limit, so v1.1.0 was never published.

| Job | Runner | Permissions | Does |
|---|---|---|---|
| **Tag = versions, CHANGELOG, test suites** | `ubuntu-24.04` | none | fails unless the tag without its `v` equals the version in `pyproject.toml`, `package.json` and both lockfiles (`bump_version.py --check`) and `CHANGELOG.md` has its section; works out the Docker Hub tags and the OCI labels (version, revision, source, `licenses=AGPL-3.0`, created, …); runs the frontend (vitest, tsc, vite build) and backend (pytest) suites in the base images `deploy/Dockerfile` pins |
| **Build, smoke-test and push linux/amd64 by digest** | `ubuntu-24.04` | none; Docker Hub secrets | builds its platform and boots it **before logging in** (the log must say `Route Me There v<version> (<commit>)`); then builds it again with `RMT_GIT_SHA`, the OCI labels, provenance (`mode=max`) and an SBOM, and pushes it **by digest, without tags** |
| **Build, smoke-test and push linux/arm64 by digest** | `ubuntu-24.04-arm` | none; Docker Hub secrets | the same steps, word for word |
| **Tag the multi-arch image** | `ubuntu-24.04` | none; Docker Hub secrets | runs only when **both** builds succeeded. `docker buildx imagetools create` joins the two digests into one multi-arch index; a dry run first checks that it holds both platforms, each with its attestation. Then it writes the Docker Hub tags below, with the labels as index annotations, and prints the index digest |
| **GitHub Release** | `ubuntu-24.04` | `contents: write` | `gh release create` with the CHANGELOG section and the index digest; marked as a pre-release for pre-release tags |

So a tag never points at one architecture alone: if either build fails, no tag is written at all.

Docker Hub tags (`scripts/release_tags.py`):

| Release | Tags |
|---|---|
| `v1.2.0` | `1.2.0`, `1.2`, `1`, `latest` |
| `v1.1.5`, after 1.2.0 is out | `1.1.5`, `1.1`: floating tags never move backwards |
| `v1.3.0-rc.1` | `1.3.0-rc.1` only, never `1.3`, `1` or `latest` |

## 3. Release candidates

To try a release before it is final, cut it as `X.Y.Z-rc.N` (also `-alpha.N` or `-beta.N`): bump to
`1.3.0-rc.1`, give `CHANGELOG.md` a `## [1.3.0-rc.1] - YYYY-MM-DD` section, merge, then tag `v1.3.0-rc.1`. It gets
only its exact Docker Hub tag, and the GitHub Release is marked as a pre-release. The final release then bumps to
`1.3.0` and has its own `## [1.3.0]` section.

## 4. When something goes wrong

- **The version check fails:** the tag and the files disagree. Delete the tag (`git push --delete origin v1.2.0`,
  then `git tag -d v1.2.0`), fix it on a branch, merge and tag again. Nothing was pushed.
- **The tests or a smoke test fail:** no tag was written (a build that had already pushed leaves an untagged digest
  on Docker Hub, which nothing points at). Fix it with a pull request, then delete and re-push the tag on the new
  commit (only while nothing was published), or release the next patch version.
- **One architecture's build failed for a transient reason (a runner hiccup, a registry timeout):** use *Re-run failed
  jobs*. It rebuilds only the failed architecture, keeps the other one's digest, and then runs the tag and release
  jobs. No tag was written before.
- **The tag job or the GitHub Release step failed:** use *Re-run failed jobs*. The tag job writes the same index to
  the same tags again.
- **A bad image was published:** release a fixed patch version. Do not delete published tags that users may
  already run.

## 5. One-time setup

1. **A Docker Hub repository and access token.** Create the public repository `ejo2001/route-me-there` on Docker
   Hub (a first push would create it as well). Then create a personal access token under *Account settings →
   Personal access tokens* with **Read & Write** scope; that is all the push needs.

2. **Two repository secrets** under *Settings → Secrets and variables → Actions → New repository secret*:

   | Secret | Value |
   |---|---|
   | `DOCKERHUB_USERNAME` | the Docker Hub account name (`ejo2001`) |
   | `DOCKERHUB_TOKEN` | the access token from step 1 |

   Only the three jobs that push (the two builds and the tag job) read them, and only for tag pushes; pull
   requests from forks never receive them.

3. **A tag ruleset** so that only the maintainer can create release tags. Under *Settings → Rules → Rulesets → New
   ruleset → New tag ruleset*:

   - **Name:** `release tags`; **Enforcement status:** Active.
   - **Target tags:** *Add target → Include by pattern* `v*`.
   - **Bypass list:** add the *Repository admin* role (the maintainer).
   - **Rules:** *Restrict creations*, *Restrict updates*, *Restrict deletions* and *Block force pushes*.

   Everyone else can no longer push or move a `v*` tag, so nobody else can start a release.
