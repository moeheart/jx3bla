"""Enabled only by the explicit --loot-preview build option."""
import os
import sys

os.environ['JX3BLA_LOOT_PREVIEW'] = '1'
if not {'--preview-replay', '--release-smoke-test', '--validate-desktop', '--preview-update'}.intersection(sys.argv[1:]):
    sys.argv.append('--preview-replay')
