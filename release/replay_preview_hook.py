"""Only included in the explicit --replay-preview build. Keep validation entry points unchanged."""
import sys

if not {"--release-smoke-test", "--validate-desktop", "--preview-update"}.intersection(sys.argv[1:]):
    sys.argv.append("--offline-preview")
