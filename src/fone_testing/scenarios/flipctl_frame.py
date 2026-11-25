#!/usr/bin/env python3
"""Read one rendered frame from the FlipCTL remote panel (stdlib only)."""
import sys

import _panel


def remote_frame(panel):
    with _panel.step('Read one rendered frame from the remote panel stream'):
        return panel.frame()


def scenario(request):
    return remote_frame(_panel.Panel(request.get('port', 8899)))


if __name__ == '__main__':
    raise SystemExit(_panel.serve(sys.argv[1:], scenario, ('port',)))
