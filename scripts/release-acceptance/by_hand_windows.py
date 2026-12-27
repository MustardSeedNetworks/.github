#!/usr/bin/env python3
"""Runs only the gate's check of a release installed by hand after an undone update, on Windows.

No two published releases in a row show the fault. So with FAULT set, the older data is put back
after the nightly run, which is what an updater with the fault did.
"""
import os
import subprocess
import sys

import windows

FAULT = bool(os.environ.get("FAULT"))


def nothing(*_, **__):
    return None


def begin(run, product, releases):
    run.install(product, run.packages[product.name][0], "previous release")
    run.set_up(product)
    if not FAULT:
        return
    data, older, real = windows.DATA / product.data, r"C:\older-data", run.ps
    real(f"Stop-Service {product.service}; robocopy '{data}' {older} /MIR /COPYALL /NFL /NDL /NJH; Start-Service {product.service}")

    def ps(script, *args, **kwargs):
        if script == f"Restart-Service {product.service}":
            real(f"Stop-Service {product.service}")
            put = subprocess.run(["robocopy", older, str(data), "/MIR", "/COPYALL", "/NFL", "/NDL"], capture_output=True, text=True, errors="replace", check=False)
            print("older data put back, robocopy exited", put.returncode)
        return real(script, *args, **kwargs)
    run.ps = ps


for name in ("upgrade", "clean_install", "update_itself"):
    setattr(windows.Acceptance, name, nothing)
if FAULT:
    windows.Acceptance.undo = begin
windows.required = lambda *_, **__: []
sys.exit(windows.main())
