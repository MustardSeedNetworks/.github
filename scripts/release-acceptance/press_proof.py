#!/usr/bin/env python3
"""Runs only the gate's check that presses Install in Settings. With FAULT set, what the button starts is taken away first."""
import os
import sys

import linux
import macos

script = linux if sys.platform == "linux" else macos
FAULT = bool(os.environ.get("FAULT"))
press = script.Acceptance.press_install


def on_linux(run, releases, manual):
    for product in run.products:
        run.start()
        run.first_run(product, run.install([product], 0))
        if FAULT:
            unit = f"{product.service}-update.path"
            print(run.sh(f"systemctl stop {unit}; systemctl mask --runtime {unit} 2>&1; systemctl is-active {unit}").stdout)
        if linux.own_address(run.distro, product):
            run.listen_on_own_address(product)
        press(run, product, releases)


def on_macos(run, product, releases):
    if FAULT:
        first = run.set_up

        def without_trigger(product):
            first(product)
            job = f"/Library/LaunchDaemons/{product.service}.update.plist"
            done = run.sh(f"sudo launchctl bootout system {job}; sudo plutil -remove WatchPaths {job} && sudo launchctl bootstrap system {job}")
            print("the trigger is gone:", done.returncode, done.stderr)
        run.set_up = without_trigger
    press(run, product, releases)


def nothing(*_, **__):
    return None


script.Acceptance.upgrade = script.Acceptance.clean_install = nothing
script.required = lambda *_, **__: []
if script is linux:
    linux.Acceptance.update_itself = on_linux
else:
    macos.Acceptance.update_itself = macos.Acceptance.undo = nothing
    macos.Acceptance.press_install = on_macos
sys.exit(script.main())
