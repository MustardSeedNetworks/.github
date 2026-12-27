#!/usr/bin/env python3
"""Runs only the gate's check of a release installed by hand after an undone update, on Windows."""
import sys

import windows


def nothing(*_, **__):
    return None


def begin(run, product, releases):
    run.install(product, run.packages[product.name][0], "previous release")
    run.set_up(product)


for name in ("upgrade", "clean_install", "update_itself"):
    setattr(windows.Acceptance, name, nothing)
windows.Acceptance.undo = begin
windows.required = lambda *_, **__: []
sys.exit(windows.main())
