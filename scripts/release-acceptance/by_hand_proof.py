#!/usr/bin/env python3
"""Runs only the gate's check of a release installed by hand after an undone update.

No two published releases in a row show the fault. So with FAULT set, the update's older copy of
the data is put in its place before the nightly run, which is what an updater with the fault did.
"""
import os
import sys

import linux

FAULT = bool(os.environ.get("FAULT"))


def only(run, releases, manual):
    for product in run.products:
        update = f"{product.binary} update --source {releases} 2>&1"
        run.start()
        run.first_run(product, run.install([product], 0))
        run.undo(product, update)
        if FAULT:
            saved = f"/run/older-data"
            run.sh(f"cp -a {product.data} {saved}")
            mark = run.mark

            def replaced(product):
                kept = mark(product)
                print("replaced:", run.sh(f"systemctl stop {product.service}; cp -a {product.data} /run/newer; find {product.data} -mindepth 1 -delete; "
                                          f"cp -a {saved}/. {product.data}/; ls /var/lib -A 2>&1").stdout)
                return kept
            run.mark = replaced
        run.install_after_undo(product, update)
        print(run.sh(f"ls -A /var/lib | grep update; journalctl --no-pager -n 12 -u {product.service}-update -u {product.service}-update-boot").stdout)


linux.Acceptance.clean_install = linux.Acceptance.upgrade = lambda *_, **__: None
linux.Acceptance.update_itself = only
linux.required = lambda *_, **__: []
sys.exit(linux.main())
