#!/usr/bin/env python3
"""Request run and uninstall of an unknown app through the app manager (stdlib only)."""
import sys
import uuid

import _panel


def app_unknown(panel):
    key = 'qa-missing-' + uuid.uuid4().hex
    with _panel.step('List the installed apps through the app manager'):
        before = _panel.app_inventory(panel.installed_apps())
    with _panel.step('Request run and uninstall of an app key that does not exist'):
        answers = {'run': panel.run_app(key), 'remove': panel.remove_app(key)}
    with _panel.step('List the installed apps again'):
        after = _panel.app_inventory(panel.installed_apps())
    return {'answers': answers, 'inventory_unchanged': before == after}


def scenario(request):
    return app_unknown(_panel.Panel(request.get('port', 8899)))


if __name__ == '__main__':
    raise SystemExit(_panel.serve(sys.argv[1:], scenario, ('port',)))
