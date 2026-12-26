# MustardSeedNetworks — shared CI & automation infrastructure

The **one place** for cross-repo policy shared by `seed`, `stem`, and `niac-go`.
The goal: make a fleet-wide change by editing **one file here**, not three repos.

## What lives here

| File | Purpose |
|------|---------|
| `default.json` | Renovate policy preset. Repos extend it with `{ "extends": ["github>MustardSeedNetworks/.github"] }`. Edit dependency/lockstep policy here. |
| `presets/post-upgrade-generate.json` | Opt-in Renovate preset. A repo that generates code extends `github>MustardSeedNetworks/.github//presets/post-upgrade-generate` so buf, protoc, and Connect bumps run `make generate generate-ts`. |
| `presets/rebase-when-behind.json` | Opt-in Renovate preset. The fleet default rebases only on conflicts. A repo with no merge queue whose branch protection requires the head to be up to date extends `github>MustardSeedNetworks/.github//presets/rebase-when-behind` after the fleet preset, which sets `rebaseWhen` to `behind-base-branch`. |
| `.github/workflows/*.yml` (reusable) | Shared `workflow_call` CI gates. Repos call them via `uses: MustardSeedNetworks/.github/.github/workflows/<name>.yml@<sha>`. The product-CI set is `ci-changes`, `ci-backend` (Linux, macOS, Windows), `ci-race`, `ci-frontend`, `ci-storybook`, `ci-e2e` (Playwright chromium/webkit shards), `ci-workflow-lint` (actionlint, zizmor), `ci-security` (govulncheck, npm audit, Trivy, gosec), and `ci-complete`. `ci-complete` runs `if: ${{ !cancelled() }}`. `ui-visual` (UI-C-GATE-2) runs a product's Storybook control-scale and screenshot spec in the merge queue, and on a pull request that changes the UI; its baselines are written by a `workflow_dispatch` run in the pinned Playwright image. Inputs are in each workflow's header. |
| `.github/actions/*` (composite) | Shared job steps, including `setup-go` and `setup-node`, the fleet's one copy of each (caches save on the default branch only). Repos call them via `uses: MustardSeedNetworks/.github/.github/actions/<name>@<sha>`. The reusable product workflows pin `apt-install` and `flake-budget` the same way, because a relative `uses: ./` inside a called workflow resolves in the caller. |
| `.github/actions/windows-msi`, `windows-msi-smoke` | The fleet Windows installer (FR-F3): one WiX v5 source every product builds its MSI from (service, data-directory ACL, Domain/Private firewall rule, certificate trust, first-run page opened as the console user, Npcap fetched from npcap.com when missing, every running copy of the product and its optional helper binaries stopped before every file change, never a restart of the machine, what is set on the service itself (environment, recovery options, delayed start, but not a logon account) and a scheduled task that was switched off kept when a newer version replaces an older one or fails to, so that a package's new defaults for these reach new installs only (if the power fails in the moment when a failed upgrade is being undone, the earlier version can start without these settings; installing again puts them back), a service that was stopped left stopped, whether the upgrade succeeds or fails, a per-user sign-in Run value and runtime directories with their own SDDL that every uninstall removes, clean uninstall that keeps data unless `PURGE=1` and refuses while an update is unfinished (it takes one firewall rule of the installer's name, `<Product> web interface`, so if somebody added a second one of that name, one stays), exit code 1603 from an uninstall that removed the product but not everything of it, with `%ProgramFiles%\<Product> - left after removal.txt` saying what stayed and what to do, silent `msiexec /qn`), and the install/uninstall test that proves the host is back as it was. CI builds Trellis into a test MSI and runs that test over every change to them. The steps call the product's own CLI (`setup reset`, `setup link`, `install-ca`, roots `setupcode.CLI` / `truststore.CLI`) or a small program inside the package, roots' `cmd/msihelper`, which the action builds from the roots version in the product's `go.mod`. Unsigned unless `sign: 'true'` with the signing secrets. |
| `policy/tool-pins.txt` | The major every fleet repo pins for each shared third-party action. `ci-conformance` fails a repo off it; bump it here before merging a Renovate major. |
| `profile/README.md` | The organization profile shown at <https://github.com/MustardSeedNetworks>. Logo lives beside it. |
| `SECURITY.md`, `CODE_OF_CONDUCT.md` | Org-wide defaults GitHub applies to every repo that has no file of its own. Product repos keep their own. |
| `scripts/phone-width/` | The fleet's 390×844 gate — one definition of "works at phone width", run through the reusable `phone-width.yml`. Adopted per repo, so a new rule never goes live fleet-wide unannounced. See `scripts/phone-width/README.md`. |
| `scripts/fleet-status.py` | Writes the fleet `STATUS.md`: plans of record, open PRs, CI on main, releases, and — on the driver host — driver health and working trees. `fleet-status.yml` runs the GitHub half on dispatch. |
| `scripts/check-actionable-errors.py` | Report-only scan for error handling that tells nobody anything: empty and opaque `catch` blocks, `String(err)`, toast-only failures (UI), and Go handlers writing a 5xx without logging. Annotates findings as warnings; `--strict` fails on any. Run through the reusable `actionable-errors.yml` (inputs `ui-dir`, `go-dir`, `strict`), adopted per repo. It is a heuristic and has no suppression comment: fix the handler. |
| `scripts/check-delivery-rules.py` | Holds a PR to the delivery rules: at most 3 open PRs of ours per repo, a warning over 400 changed lines and a `Size:` reason over 1,500, and a named second reader for files in `policy/sensitive-paths/<repo>.txt`. Bots, release PRs and the merge queue skip it. Runs in the `pr-lint` action's `body` rule. |
| `scripts/check-release-artifacts.py` | Checks that a product's latest release published exactly the artifacts its `.github/release-artifacts.txt` declares, each with its SBOM and cosign bundle, plus checksums and provenance. `release-conformance.yml` runs it daily over the four products. |
| `scripts/i18n/` | The fleet i18n gate — one canonical copy of the checks; each repo keeps only its own glossary, banned vocabulary and locales. See `scripts/i18n/README.md`. |
| `.github/actions/publish-tested-release` | Takes a release out of draft, if its files and digests are still the ones the release gate (`release-gate.yml`) tested. An empty list is refused. |
| `.github/actions/release-page` | Writes a draft release's page from the tag's `CHANGELOG.md` section, breaking changes first, with "Before you upgrade" on top from the `docs/upgrade-notes/*.md` files the version added or changed. Fails when a breaking change is missing, so the caller's publish step, which must come after it, never runs. |
| `.github/actions/cosign-retry` | Makes `cosign sign-blob` try up to 3 times for the rest of the job, goreleaser included, then fail. Goes after the step that installs cosign. |
| `.github/actions/attest-provenance` | GitHub's build-provenance attestation, tried up to 3 times. Takes a checksums file, outputs `bundle-path`. |
| `.github/actions/short-checks` | The short Linux gates in one job: secret scan, actionable errors, actionlint, zizmor, CI conformance and the notes of a pending release. Every check runs even if an earlier one failed. |
| `scripts/repo-checks/` | The repo-local gates and tools the products used to copy (banned vocabulary, `@layer components` variants, output escaping, the TypeScript strictness contract, Go package reachability, stale test binaries, generated-type drift, release notes, the release Go toolchain, the favicon builder, the licenses of the software built into a product). `run.sh <tool> -- args` runs one with its arguments. CI runs them through the `repo-checks` composite action; `make test` and the hooks run them through each repo's `scripts/shared-check.sh`, a copy of `shared-check-shim.sh` that reads the same pin from `ci.yml`. Each repo keeps only its own exclusion list, output-escaping allow-list and reachability baseline. |

## Discipline

Share **undifferentiated plumbing** only (dependency versions, CI gates, build
contract, release pipeline, security-crypto policy). **Never** share product
code — product features and authz wrappers stay per-repo, each repo owning its
own implementation.

The shared interface theme is the one deliberate exception (owner, 2026-09-15).
It is undifferentiated by definition — the four products are meant to look like
one company — and keeping it per-repo is what let the copies drift into three
versions with every repo green. It is shared as a **checked file**, not as a
package: decision D6 (no shared TS package) stands, each repo still owns its
copy, and `ci-conformance` fails the copy that disagrees. The **brand** tokens
that make a product itself — `product-<name>.css` — stay per-repo.

See the remediation plan for the full rationale and the duplication scorecard.

## Checking a PR title and body locally

Every product repo lints PR titles and bodies with `.github/actions/pr-lint`,
run by the required `Lint PR Title` and `Lint PR Body` jobs. Run the same rules
before `gh pr create`; from a product repo checkout:

```sh
python3 path/to/.github/scripts/check-pr-body.py --title 'fix(api): handle empty body' --body-file body.md
```

The script reads the rules out of `.github/actions/pr-lint/action.yml` instead of
keeping a copy, so it cannot drift from CI: beside it in a checkout of this repo,
or fetched from GitHub at `--ref` (default `main`) when piped in. It exits 2 if the
action changes shape in a way it cannot read. Product repos expose it as
`make pr-check`.
