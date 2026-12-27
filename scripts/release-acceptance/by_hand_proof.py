#!/usr/bin/env python3
"""Runs only the gate's check of a release installed by hand after an undone update."""
import sys

import linux


def only(run, releases, manual):
    for product in run.products:
        update = f"{product.binary} update --source {releases} 2>&1"
        run.start()
        run.first_run(product, run.install([product], 0))
        run.undo(product, update)
        run.install_after_undo(product, update)


linux.Acceptance.clean_install = linux.Acceptance.upgrade = lambda *_, **__: None
linux.Acceptance.update_itself = only
linux.required = lambda *_, **__: []
sys.exit(linux.main())
