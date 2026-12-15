#!/usr/bin/env node
// Resolves the fleet preset the way Renovate does and checks the grouping
// and post-upgrade behaviour the structural test cannot see: a later
// packageRule really does take the shared-workflow pins out of "github
// actions", and the opt-in generate preset really does attach its command.
//
// Run from the repo root, after `npm ci` in scripts/renovate-soak:
//   node scripts/renovate-soak/test-groups.mjs

import { readFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import process from 'node:process'
import { fileURLToPath } from 'node:url'

const root = resolve(dirname(fileURLToPath(import.meta.url)), '../..')

const { resolveConfigPresets } = await import('renovate/dist/config/presets/index.js')
const { applyPackageRules } = await import('renovate/dist/util/package-rules/index.js')
const { mergeChildConfig } = await import('renovate/dist/config/utils.js')

const failures = []

function fail(message) {
  failures.push(message)
}

const { config: resolved } = await resolveConfigPresets(
  JSON.parse(readFileSync(resolve(root, 'default.json'), 'utf8')),
)

const effective = (update) =>
  applyPackageRules({
    ...mergeChildConfig(resolved, resolved[update.manager] ?? {}),
    ...update,
  })

if (resolved.rebaseWhen !== 'conflicted') {
  fail(`resolved rebaseWhen is ${JSON.stringify(resolved.rebaseWhen)}, not "conflicted"`)
}

const behind = JSON.parse(readFileSync(resolve(root, 'presets/rebase-when-behind.json'), 'utf8'))
const optedIn = mergeChildConfig(resolved, behind)
if (optedIn.rebaseWhen !== 'behind-base-branch') {
  fail(
    `extending rebase-when-behind after the fleet preset left rebaseWhen ${JSON.stringify(optedIn.rebaseWhen)}`,
  )
}
const wrongOrder = mergeChildConfig(behind, resolved)
if (wrongOrder.rebaseWhen !== 'conflicted') {
  fail(
    `the fleet preset no longer overrides an earlier rebaseWhen (${JSON.stringify(wrongOrder.rebaseWhen)}); the opt-in must be listed after it`,
  )
}
if (resolved.timezone !== 'America/New_York') {
  fail(`resolved timezone is ${JSON.stringify(resolved.timezone)}`)
}
if (JSON.stringify(resolved.schedule).includes('at any time')) {
  fail(`resolved schedule still contains "at any time": ${JSON.stringify(resolved.schedule)}`)
}

const shared = await effective({
  manager: 'github-actions',
  depName: 'MustardSeedNetworks/.github/.github/workflows/semgrep.yml',
  packageName: 'MustardSeedNetworks/.github/.github/workflows/semgrep.yml',
  datasource: 'github-tags',
  updateType: 'digest',
})
if (shared.groupName !== 'shared workflows' || shared.groupSlug !== 'shared-workflows') {
  fail(
    `a .github workflow pin grouped as ${JSON.stringify(shared.groupName)} / ${JSON.stringify(shared.groupSlug)}, not shared workflows`,
  )
}

const action = await effective({
  manager: 'github-actions',
  depName: 'MustardSeedNetworks/.github/.github/actions/apt-install',
  packageName: 'MustardSeedNetworks/.github/.github/actions/apt-install',
  datasource: 'github-tags',
  updateType: 'digest',
})
if (action.groupName !== 'shared workflows') {
  fail(`a .github composite action grouped as ${JSON.stringify(action.groupName)}`)
}

for (const depName of ['python', 'semgrep']) {
  const pair = await effective({
    manager: depName === 'python' ? 'github-actions' : 'regex',
    depName,
    packageName: depName,
    packageFile: '.github/workflows/semgrep.yml',
    datasource: depName === 'python' ? 'github-releases' : 'pypi',
    updateType: 'minor',
  })
  if (pair.groupName !== 'semgrep') {
    fail(`semgrep.yml's ${depName} grouped as ${JSON.stringify(pair.groupName)}, not "semgrep"`)
  }
}

const goLicenses = await effective({
  manager: 'regex',
  depName: 'github.com/google/go-licenses',
  packageName: 'github.com/google/go-licenses',
  packageFile: '.github/workflows/license-check.yml',
  datasource: 'go',
  updateType: 'major',
})
if (goLicenses.allowedVersions !== '<2') {
  fail(`go-licenses is not held below v2 (.github#404): ${JSON.stringify(goLicenses.allowedVersions)}`)
}

const pipManager = resolved.customManagers.find((m) => m.datasourceTemplate === 'pypi')
const pipLine = new RegExp(pipManager?.matchStrings[0] ?? '$^').exec(
  'pip install --only-binary=:all: "semgrep==1.189.0"',
)
if (pipLine?.groups?.depName !== 'semgrep' || pipLine?.groups?.currentValue !== '1.189.0') {
  fail(`the pypi manager does not read semgrep.yml's install line: ${JSON.stringify(pipLine?.groups)}`)
}

const checkout = await effective({
  manager: 'github-actions',
  depName: 'actions/checkout',
  packageName: 'actions/checkout',
  datasource: 'github-tags',
  updateType: 'digest',
})
if (checkout.groupName !== 'github actions') {
  fail(`actions/checkout grouped as ${JSON.stringify(checkout.groupName)}, not "github actions"`)
}

for (const update of [
  { manager: 'npm', depName: '@playwright/test', datasource: 'npm' },
  { manager: 'regex', depName: 'mcr.microsoft.com/playwright', datasource: 'docker' },
]) {
  const pw = await effective({ ...update, packageName: update.depName, updateType: 'patch' })
  if (pw.groupName !== 'playwright') {
    fail(`${update.depName} grouped as ${JSON.stringify(pw.groupName)}, not "playwright"`)
  }
  // mcr.microsoft.com returns no release timestamp: timestamp-required held the
  // image forever and the npm half shipped alone (G-25). Only the image is relaxed.
  const want = update.datasource === 'docker' ? 'timestamp-optional' : undefined
  if (pw.minimumReleaseAgeBehaviour !== want) {
    fail(
      `${update.depName} minimumReleaseAgeBehaviour is ${JSON.stringify(pw.minimumReleaseAgeBehaviour)}, not ${JSON.stringify(want)}`,
    )
  }
}

const vite = await effective({ manager: 'npm', depName: 'vite', packageName: 'vite', datasource: 'npm', updateType: 'patch' })
if (vite.groupName !== 'frontend toolchain') {
  fail(`vite grouped as ${JSON.stringify(vite.groupName)}, not "frontend toolchain"`)
}

// Weekly batching: every other non-major npm update is one PR, while the named
// groups (exact peers, pins that move in step) keep their own. Majors stay apart.
const WEEKLY = JSON.stringify(['* 0-5 * * 1'])
for (const [depName, updateType, want] of [
  ['lucide-react', 'minor', 'frontend dependencies'],
  ['@tanstack/react-query', 'patch', 'frontend dependencies'],
  ['storybook', 'minor', 'frontend dependencies'],
  ['@storybook/react-vite', 'patch', 'frontend dependencies'],
  ['@connectrpc/connect', 'minor', 'connectrpc'],
  ['markdownlint-cli2', 'patch', 'markdownlint'],
  ['@vitest/coverage-v8', 'patch', 'frontend toolchain'],
]) {
  const cfg = await effective({ manager: 'npm', depName, packageName: depName, datasource: 'npm', updateType })
  if (cfg.groupName !== want) {
    fail(`${depName} ${updateType} grouped as ${JSON.stringify(cfg.groupName)}, not ${JSON.stringify(want)}`)
  }
  if (JSON.stringify(cfg.schedule) !== WEEKLY) {
    fail(`${depName} schedule is ${JSON.stringify(cfg.schedule)}, not ${WEEKLY}`)
  }
}
const lucideMajor = await effective({
  manager: 'npm',
  depName: 'lucide-react',
  packageName: 'lucide-react',
  datasource: 'npm',
  updateType: 'major',
})
if (lucideMajor.groupName === 'frontend dependencies' || lucideMajor.automerge !== false) {
  fail(`a lucide-react major grouped as ${JSON.stringify(lucideMajor.groupName)} with automerge ${lucideMajor.automerge}`)
}
const lockFileMaintenance = await effective({ manager: 'npm', updateType: 'lockFileMaintenance' })
if (JSON.stringify(resolved.lockFileMaintenance?.schedule) !== WEEKLY) {
  fail(`lockFileMaintenance schedule is ${JSON.stringify(resolved.lockFileMaintenance?.schedule)}, not ${WEEKLY}`)
}
if (lockFileMaintenance.groupName === 'frontend dependencies') {
  fail('lockFileMaintenance joined the frontend dependencies group')
}
// Fleet policy and security fixes must not wait for Monday.
if (JSON.stringify(shared.schedule) === WEEKLY) {
  fail('shared workflow pins fell onto the weekly schedule')
}
const goPatch = await effective({
  manager: 'gomod',
  depName: 'go',
  packageName: 'go',
  datasource: 'golang-version',
  updateType: 'patch',
})
if (JSON.stringify(goPatch.schedule) !== JSON.stringify(['at any time']) || goPatch.minimumReleaseAge) {
  fail(`go patch releases wait: schedule ${JSON.stringify(goPatch.schedule)}, soak ${JSON.stringify(goPatch.minimumReleaseAge)}`)
}
if (JSON.stringify(resolved.vulnerabilityAlerts?.schedule) !== JSON.stringify(['at any time'])) {
  fail(`vulnerabilityAlerts schedule is ${JSON.stringify(resolved.vulnerabilityAlerts?.schedule)}`)
}

// Toolchain bumps can break what light PR CI skips (E2E, race), and a label
// added after a PR opens does not trigger a run: Renovate must open them with
// full-ci (G-26). Every non-major npm bump now rides the weekly frontend
// dependencies group, which carries it too; Go module bumps stay light.
for (const [update, want] of [
  [{ manager: 'npm', depName: 'vite', datasource: 'npm' }, true],
  [{ manager: 'npm', depName: '@playwright/test', datasource: 'npm' }, true],
  [{ manager: 'regex', depName: 'mcr.microsoft.com/playwright', datasource: 'docker' }, true],
  [{ manager: 'gomod', depName: 'go', datasource: 'golang-version' }, true],
  [{ manager: 'npm', depName: 'zod', datasource: 'npm' }, true],
  [{ manager: 'gomod', depName: 'github.com/spf13/cobra', datasource: 'go' }, false],
]) {
  const cfg = await effective({ ...update, packageName: update.depName, updateType: 'patch' })
  const labels = [...(cfg.labels ?? []), ...(cfg.addLabels ?? [])]
  if (labels.includes('full-ci') !== want) {
    fail(`${update.depName} (${JSON.stringify(cfg.groupName)}) labels ${JSON.stringify(labels)}: full-ci should be ${want ? 'present' : 'absent'}`)
  }
}

const { config: generate } = await resolveConfigPresets(
  JSON.parse(readFileSync(resolve(root, 'presets/post-upgrade-generate.json'), 'utf8')),
)
const generated = await applyPackageRules({
  ...generate,
  manager: 'regex',
  depName: 'github.com/bufbuild/buf/cmd/buf',
  packageName: 'github.com/bufbuild/buf/cmd/buf',
  datasource: 'go',
  updateType: 'minor',
})
const commands = generated.postUpgradeTasks?.commands ?? []
if (commands.join('\n') !== 'make generate generate-ts') {
  fail(`buf bump postUpgradeTasks are ${JSON.stringify(generated.postUpgradeTasks)}`)
}
if (generated.postUpgradeTasks?.executionMode !== 'branch') {
  fail(`postUpgradeTasks executionMode is ${JSON.stringify(generated.postUpgradeTasks?.executionMode)}`)
}

const connect = await applyPackageRules({
  ...generate,
  manager: 'npm',
  depName: '@connectrpc/connect',
  packageName: '@connectrpc/connect',
  datasource: 'npm',
  updateType: 'minor',
})
if ((connect.postUpgradeTasks?.commands ?? []).join('\n') !== 'make generate generate-ts') {
  fail(`@connectrpc/connect did not pick up the generate command: ${JSON.stringify(connect.postUpgradeTasks)}`)
}

const unrelated = await applyPackageRules({
  ...generate,
  manager: 'npm',
  depName: 'react',
  packageName: 'react',
  datasource: 'npm',
  updateType: 'patch',
})
if (unrelated.postUpgradeTasks?.commands?.length) {
  fail(`react picked up a generate command: ${JSON.stringify(unrelated.postUpgradeTasks)}`)
}

if (failures.length > 0) {
  console.error('FAIL: renovate grouping did not survive preset resolution')
  for (const message of failures) console.error(`  - ${message}`)
  process.exit(1)
}

console.log('OK: shared workflow pins group together; non-major npm batches weekly; buf and Connect bumps carry make generate generate-ts')
