"""Render an offline JX3BLA site candidate. Never install or reload nginx."""
import argparse
from hashlib import sha256
from pathlib import Path


BASELINE = "e43e25a6c6535061485eee925f3bb0649a7e30e2b2d67f03e260e8eaf440d88f"
HERE = Path(__file__).resolve().parent


def _compress_public_queries(site):
    # Reuse the exact proxy settings for both groups. Percentiles have their own
    # negotiated representations and ETags. Keep account and upload replies separate.
    start = site.index("    location ~ ^/(getAnnouncement")
    stop = site.index("\n    }", start) + len("\n    }")
    block = site[start:stop]
    routes, proxy = block.split(")(/|$) {", 1)
    private, public = routes.split("|showReplayPro", 1)
    gzip = """
        gzip on;
        gzip_vary on;
        gzip_min_length 1024;
        gzip_types application/json;"""
    return (site[:start] + private + ")(/|$) {" + proxy +
            "\n\n    location ~ ^/(showReplayPro" + public + ")(/|$) {" + gzip + proxy + site[stop:])


def render(source):
    # The old API-only limit_rate must not override the new vhost policy.
    # Reject drift, including changes to HTTPS, private loot pages and ACLs.
    source = source.replace(b"\r\n", b"\n")
    if sha256(source).hexdigest() != BASELINE:
        raise ValueError("警长站点配置与 2026-12-12 基线不符，请重新核对差异。")
    old = source.decode("utf-8")
    site = old[old.index("server {"):]
    site = site.replace("        limit_rate $jx3bla_send_rate;\n", "")
    site = site.replace("        # Keep the inherited combined log and collect sizes only on these routes.\n", "")
    # A non-buffered upstream response disables nginx's own limit_rate. Keep
    # bounded memory buffers on the way out and stream only the request body.
    site = site.replace("        proxy_http_version 1.1;",
                        "        proxy_http_version 1.1;\n"
                        "        proxy_request_buffering off;\n"
                        "        proxy_buffering on;\n"
                        "        proxy_max_temp_file_size 0;")
    anchor = "    client_max_body_size 200m;"
    site = site.replace(anchor, anchor + "\n\n" + (HERE / "site.conf").read_text(encoding="utf-8").rstrip())
    site = site.replace("    location /assets/ { try_files $uri =404; }",
                        """    location /assets/ {
        gzip on;
        gzip_vary on;
        gzip_min_length 1024;
        gzip_types application/javascript text/javascript text/css image/svg+xml;
        try_files $uri =404;
    }""")
    return (HERE / "http.conf").read_text(encoding="utf-8") + "\n" + _compress_public_queries(site) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("candidate", type=Path)
    args = parser.parse_args()
    candidate = render(args.source.read_bytes()).encode("utf-8")
    with args.candidate.open("xb") as output:
        output.write(candidate)
    print(sha256(candidate).hexdigest(), args.candidate)


if __name__ == "__main__":
    main()
