"""Publish an already verified HTTPS download via the production SSH account."""
import argparse
import json
import subprocess
from urllib.parse import urlencode, urlsplit

from Constants import ANNOUNCEMENT, EDITION


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ssh-host', required=True, help="正式机 SSH 配置名")
    parser.add_argument('--url', required=True, help="已验收的 HTTPS 下载地址")
    args = parser.parse_args()
    link = urlsplit(args.url)
    if link.scheme != 'https' or not link.hostname or link.username or link.password:
        parser.error('需要有效的 HTTPS 下载地址')
    fields = dict(version=EDITION, announcement=ANNOUNCEMENT, updateurl=args.url)
    body = urlencode({'jdata': json.dumps(fields, ensure_ascii=False)}).encode('ascii')
    result = subprocess.run(
        ['ssh', '--', args.ssh_host, 'curl -fsS --max-time 30 --data-binary @- '
         'http://127.0.0.1:8009/setAnnouncement'],
        input=body, stdout=subprocess.PIPE, check=True)
    if json.loads(result.stdout).get('result') != 'success':
        raise RuntimeError('正式服未确认公告写入')
    print(f'公告已更新到 {EDITION}')


if __name__ == '__main__':
    main()
